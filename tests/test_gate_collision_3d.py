"""Deterministic tests for pure-NumPy 3D collision, height, and coverage solver."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pytest

from eprjphys.core.gate_findings import exit_code
from eprjphys.core.ir import BoardGeometry, Component, Model3DBinding, Pad
from eprjphys.core.schematic_ir import Component3DAnchor, Mesh3DSnapshot
from eprjphys.solvers.collision_3d import (
    TriangleBVH,
    anchors_from_board,
    audit_collision_3d,
    check_bvh_surface_intersection,
    identify_board_solid,
    point_inside_bvh,
    run_collision_3d,
    segment_solids,
)

# ---------------------------------------------------------------------------
# Synthetic geometry helpers (pure NumPy + Wavefront OBJ text builder)
# ---------------------------------------------------------------------------

_BOX_TRIS = np.array(
    [
        # -Z (bottom)
        [0, 2, 1],
        [0, 3, 2],
        # +Z (top)
        [4, 5, 6],
        [4, 6, 7],
        # -Y (front)
        [0, 1, 5],
        [0, 5, 4],
        # +Y (back)
        [2, 3, 7],
        [2, 7, 6],
        # -X (left)
        [0, 4, 7],
        [0, 7, 3],
        # +X (right)
        [1, 2, 6],
        [1, 6, 5],
    ],
    dtype=np.int64,
)


def _make_box_verts(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> np.ndarray:
    return np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )


def _build_obj_text(boxes: list[tuple[float, float, float, float, float, float]]) -> str:
    """Emit a Wavefront .obj string containing one closed box per tuple."""
    lines: list[str] = []
    v_offset = 1
    for idx, box in enumerate(boxes):
        lines.append(f"o solid_{idx}")
        verts = _make_box_verts(*box)
        for x, y, z in verts:
            lines.append(f"v {x:.6f} {y:.6f} {z:.6f}")
        for a, b, c in _BOX_TRIS:
            lines.append(f"f {a + v_offset} {b + v_offset} {c + v_offset}")
        v_offset += 8
    return "\n".join(lines) + "\n"


def _parse_obj_text(obj_text: str) -> Mesh3DSnapshot:
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for raw in obj_text.splitlines():
        line = raw.strip()
        if line.startswith("v "):
            parts = line.split()
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif line.startswith("f "):
            parts = [int(tok.split("/")[0]) - 1 for tok in line.split()[1:]]
            for k in range(1, len(parts) - 1):
                faces.append((parts[0], parts[k], parts[k + 1]))
    return Mesh3DSnapshot(
        vertices=np.asarray(verts, dtype=np.float64),
        faces=np.asarray(faces, dtype=np.int64),
        source="synthetic.obj",
    )


def _make_boxes_mesh(
    boxes: list[tuple[float, float, float, float, float, float]],
) -> Mesh3DSnapshot:
    return _parse_obj_text(_build_obj_text(boxes))


def _make_anchor(
    refdes: str,
    x: float,
    y: float,
    *,
    layer: str = "top",
    half_pad: float = 0.6,
    model_uuid: str = "mdl-uuid",
    exported: bool = True,
) -> Component3DAnchor:
    return Component3DAnchor(
        refdes=refdes,
        layer=layer,
        x_mm=x,
        y_mm=y,
        pad_boxes_mm=((x - half_pad, y - half_pad, x + half_pad, y + half_pad),),
        model_uuid=model_uuid,
        model_title=f"3D_{refdes}" if model_uuid else "",
        exported=exported,
    )


# ---------------------------------------------------------------------------
# Architecture guardrail test
# ---------------------------------------------------------------------------


def test_collision_3d_architecture_guardrails() -> None:
    """collision_3d must never import adapters or forbidden external packages."""
    src_path = Path("src/eprjphys/solvers/collision_3d.py")
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    forbidden = {"trimesh", "FreeCAD", "PIL", "cv2", "shapely"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in forbidden
                assert not alias.name.startswith("eprjphys.adapters")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in forbidden
            assert not node.module.startswith("eprjphys.adapters")


# ---------------------------------------------------------------------------
# Stage 1: Vertex welding & connected-component segmentation
# ---------------------------------------------------------------------------


def test_segment_solids_welds_triangle_soup_and_computes_volume() -> None:
    """Unwelded soup (36 verts/box + <5e-6 mm jitter) welds into 2 exact solids."""
    box1 = _make_box_verts(0.0, 0.0, 0.0, 50.0, 40.0, 1.6)  # 2000 mm^2, 3200 mm^3
    box2 = _make_box_verts(10.0, 10.0, 1.6, 12.0, 13.0, 5.6)  # 6 mm^2, 24 mm^3

    # Explode every triangle into independent vertices with tiny quantization noise.
    rng = np.random.default_rng(42)
    tri_verts_1 = box1[_BOX_TRIS].reshape(-1, 3) + rng.uniform(-2e-6, 2e-6, (36, 3))
    tri_verts_2 = box2[_BOX_TRIS].reshape(-1, 3) + rng.uniform(-2e-6, 2e-6, (36, 3))
    all_verts = np.vstack([tri_verts_1, tri_verts_2])
    all_faces = np.arange(72, dtype=np.int64).reshape(-1, 3)

    solids = segment_solids(Mesh3DSnapshot(vertices=all_verts, faces=all_faces))
    assert len(solids) == 2

    # Largest XY area solid comes first (the PCB substrate).
    board_solid, comp_solid = solids
    assert board_solid.vertex_count == 8
    assert board_solid.face_count == 12
    assert board_solid.xy_area_mm2 == pytest.approx(2000.0, abs=1e-3)
    assert board_solid.signed_volume_mm3 == pytest.approx(3200.0, abs=1e-2)

    assert comp_solid.vertex_count == 8
    assert comp_solid.xy_area_mm2 == pytest.approx(6.0, abs=1e-3)
    assert comp_solid.signed_volume_mm3 == pytest.approx(24.0, abs=1e-3)

    board_surf, others = identify_board_solid(solids)
    assert board_surf is not None
    assert board_surf.top_z_mm == pytest.approx(1.6, abs=1e-4)
    assert board_surf.bottom_z_mm == pytest.approx(0.0, abs=1e-4)
    assert len(others) == 1


# ---------------------------------------------------------------------------
# Stage 2: Attribution (multi-solid, opposite-side penalty, unmapped)
# ---------------------------------------------------------------------------


def test_attribution_multi_solid_and_opposite_side_penalty() -> None:
    """Multi-solid component groups together; top/bottom at same XY stay separate."""
    board_box = (0.0, 0.0, 0.0, 40.0, 40.0, 1.6)
    # Top component U1 at (10, 10) with two solids: body + shield
    u1_body = (9.0, 9.0, 1.6, 11.0, 11.0, 3.0)
    u1_shield = (10.5, 9.5, 3.0, 11.5, 10.5, 3.5)
    # Bottom component U2 directly underneath at (10.2, 10.0)
    u2_body = (9.2, 9.0, -1.4, 11.2, 11.0, 0.0)
    # Stray solid far away (> 4.0 mm from all anchors)
    stray = (30.0, 30.0, 1.6, 31.0, 31.0, 2.6)

    mesh = _make_boxes_mesh([board_box, u1_body, u1_shield, u2_body, stray])
    anchors = [
        _make_anchor("U1", 10.0, 10.0, layer="top", half_pad=1.0),
        _make_anchor("U2", 10.2, 10.0, layer="bottom", half_pad=1.0),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    assert len(res.mapped_components["U1"]) == 2
    assert len(res.mapped_components["U2"]) == 1
    assert len(res.unmapped_solid_ids) == 1

    unmapped_findings = [f for f in res.findings if f.code == "UNMAPPED"]
    assert len(unmapped_findings) == 1
    assert unmapped_findings[0].severity == "warning"

    res_strict = audit_collision_3d(mesh, anchors=anchors, strict=True)
    assert any(f.code == "UNMAPPED" and f.severity == "error" for f in res_strict.findings)
    assert not res_strict.passed


# ---------------------------------------------------------------------------
# Stage 3: Intersecting cubes, touching cubes, fully nested cube, separated
# ---------------------------------------------------------------------------


def test_point_inside_bvh_watertight_on_diagonal() -> None:
    """point_inside_bvh handles exact center (0.5, 0.5, 0.5) on cube face diagonal."""
    verts = _make_box_verts(0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
    bvh = TriangleBVH(verts, _BOX_TRIS)
    pts = np.array(
        [
            [0.5, 0.5, 0.5],  # exact face diagonal in YZ
            [0.1, 0.2, 0.3],
            [-0.1, 0.5, 0.5],
            [1.1, 0.5, 0.5],
            [0.5, 1.2, 0.5],
        ],
        dtype=np.float64,
    )
    inside = point_inside_bvh(pts, bvh)
    assert inside.tolist() == [True, True, False, False, False]


def test_intersecting_cubes_report_error_with_accurate_volume() -> None:
    """Two overlapping cubes (overlap = 1.0 x 1.5 x 2.0 = 3.0 mm^3) -> INTERSECTION error."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)
    cube_b = (11.0, 10.5, 1.6, 13.0, 12.5, 3.6)  # overlaps [11, 12] x [10.5, 12] x [1.6, 3.6]

    mesh = _make_boxes_mesh([board_box, cube_a, cube_b])
    anchors = [
        _make_anchor("C1", 11.0, 11.0, half_pad=0.4),
        _make_anchor("C2", 12.0, 11.5, half_pad=0.4),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    inter = [f for f in res.findings if f.code == "INTERSECTION"]
    assert len(inter) == 1
    assert inter[0].severity == "error"
    assert inter[0].refs == ("C1", "C2")
    assert inter[0].metrics["shared_volume_mm3"] == pytest.approx(3.0, rel=0.05)
    assert inter[0].metrics["surface_crossing"] is True
    assert res.verdict_status == "fail"
    assert res.passed is False


def test_touching_cubes_zero_volume_warning_vs_strict_error() -> None:
    """Face-to-face touching cubes (shared volume = 0) -> TOUCH warning / strict error."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)
    # Offset in Y/Z so corner vertices do not weld, while faces touch at x = 12.0.
    cube_b = (12.0, 10.2, 1.6, 14.0, 11.8, 3.2)

    mesh = _make_boxes_mesh([board_box, cube_a, cube_b])
    anchors = [
        _make_anchor("R1", 11.0, 11.0, half_pad=0.4),
        _make_anchor("R2", 13.0, 11.0, half_pad=0.4),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    assert not [f for f in res.findings if f.code == "INTERSECTION"]
    touches = [f for f in res.findings if f.code == "TOUCH"]
    assert len(touches) == 1
    assert touches[0].severity == "warning"
    assert touches[0].metrics["shared_volume_mm3"] == 0.0
    assert res.passed is True
    # A remaining warning is never a silent pass.
    assert res.verdict_status == "conditional"

    res_strict = audit_collision_3d(mesh, anchors=anchors, strict=True)
    touches_strict = [f for f in res_strict.findings if f.code == "TOUCH"]
    assert len(touches_strict) == 1
    assert touches_strict[0].severity == "error"
    assert res_strict.passed is False
    assert res_strict.verdict_status == "fail"


def test_fully_nested_cube_zero_surface_crossing_detected_as_intersection() -> None:
    """Inner cube completely inside outer cube has zero surface crossing but positive volume."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    outer = (10.0, 10.0, 1.6, 14.0, 14.0, 5.6)  # 4 x 4 x 4 = 64 mm^3, center (12.0, 12.0)
    inner = (12.6, 12.6, 2.0, 13.6, 13.6, 3.0)  # 1 x 1 x 1 = 1.0 mm^3, center (13.1, 13.1)

    # Verify directly that BVH surface intersection reports zero crossing and zero touch.
    bvh_outer = TriangleBVH(_make_box_verts(*outer), _BOX_TRIS)
    bvh_inner = TriangleBVH(_make_box_verts(*inner), _BOX_TRIS)
    assert check_bvh_surface_intersection(bvh_outer, bvh_inner) == (False, False)

    mesh = _make_boxes_mesh([board_box, outer, inner])
    anchors = [
        _make_anchor("U1", 11.8, 11.8, half_pad=0.3),
        _make_anchor("C1", 13.1, 13.1, half_pad=0.3),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    inter = [f for f in res.findings if f.code == "INTERSECTION"]
    assert len(inter) == 1
    assert inter[0].severity == "error"
    assert inter[0].metrics["surface_crossing"] is False
    assert inter[0].metrics["containment"] is True
    assert inter[0].metrics["shared_volume_mm3"] == pytest.approx(1.0, rel=0.05)
    assert res.passed is False
    assert res.verdict_status == "fail"


def test_separated_cubes_produce_no_collision_or_touch() -> None:
    """Well-separated, properly seated components pass cleanly."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)
    cube_b = (15.0, 10.0, 1.6, 17.0, 12.0, 3.6)

    mesh = _make_boxes_mesh([board_box, cube_a, cube_b])
    anchors = [
        _make_anchor("R1", 11.0, 11.0),
        _make_anchor("R2", 16.0, 11.0),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=True)
    assert res.findings == []
    assert res.coverage_ratio == 1.0
    assert res.passed is True
    assert res.verdict_status == "pass"


# ---------------------------------------------------------------------------
# Stage 4: HEIGHT (sink / float), OUT_OF_BOARD, NO_3D_MODEL policy
# ---------------------------------------------------------------------------


def test_height_sink_and_float_on_top_and_bottom() -> None:
    """Sinking (< -0.05 mm) and floating (> 0.80 mm) trigger HEIGHT on both sides."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    top_sink = (5.0, 5.0, 1.35, 7.0, 7.0, 3.0)  # clearance = -0.25 mm
    top_float = (15.0, 5.0, 2.70, 17.0, 7.0, 4.0)  # clearance = +1.10 mm
    bot_sink = (25.0, 5.0, -1.5, 27.0, 7.0, 0.20)  # clearance = -0.20 mm
    bot_float = (35.0, 5.0, -2.5, 37.0, 7.0, -1.00)  # clearance = +1.00 mm
    top_ok = (42.0, 5.0, 1.62, 44.0, 7.0, 3.0)  # clearance = +0.02 mm (ok)

    mesh = _make_boxes_mesh([board_box, top_sink, top_float, bot_sink, bot_float, top_ok])
    anchors = [
        _make_anchor("U_TSINK", 6.0, 6.0, layer="top"),
        _make_anchor("U_TFLT", 16.0, 6.0, layer="top"),
        _make_anchor("U_BSINK", 26.0, 6.0, layer="bottom"),
        _make_anchor("U_BFLT", 36.0, 6.0, layer="bottom"),
        _make_anchor("U_OK", 43.0, 6.0, layer="top"),
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    heights = {f.refs[0]: f for f in res.findings if f.code == "HEIGHT"}
    assert set(heights.keys()) == {"U_TSINK", "U_TFLT", "U_BSINK", "U_BFLT"}
    assert heights["U_TSINK"].metrics["kind"] == "sink"
    assert heights["U_TFLT"].metrics["kind"] == "float"
    assert heights["U_BSINK"].metrics["kind"] == "sink"
    assert heights["U_BFLT"].metrics["kind"] == "float"
    assert all(f.severity == "warning" for f in heights.values())
    assert res.passed is True

    res_strict = audit_collision_3d(mesh, anchors=anchors, strict=True)
    assert all(f.severity == "error" for f in res_strict.findings if f.code == "HEIGHT")
    assert res_strict.passed is False


def test_out_of_board_warning_and_strict_error() -> None:
    """Component overhanging board XY bounds triggers OUT_OF_BOARD."""
    board_box = (0.0, 0.0, 0.0, 30.0, 30.0, 1.6)
    overhang = (28.0, 10.0, 1.6, 32.5, 14.0, 4.0)  # overhangs +X by 2.5 mm

    mesh = _make_boxes_mesh([board_box, overhang])
    anchors = [_make_anchor("J1", 29.0, 12.0, half_pad=1.0)]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    oob = [f for f in res.findings if f.code == "OUT_OF_BOARD"]
    assert len(oob) == 1
    assert oob[0].severity == "warning"
    assert oob[0].metrics["overhang_mm"] == pytest.approx(2.5, abs=1e-3)

    res_strict = audit_collision_3d(mesh, anchors=anchors, strict=True)
    assert any(f.code == "OUT_OF_BOARD" and f.severity == "error" for f in res_strict.findings)
    assert not res_strict.passed


def test_no_3d_model_distinguishes_no_model_vs_not_exported_and_conditional_verdict() -> None:
    """NO_3D_MODEL is warning + conditional by default, and error + fail under strict=True."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    u1_box = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)

    mesh = _make_boxes_mesh([board_box, u1_box])
    anchors = [
        _make_anchor("U1", 11.0, 11.0, model_uuid="uuid-u1"),
        _make_anchor("TP1", 25.0, 25.0, model_uuid=""),  # no-model
        _make_anchor("U2", 35.0, 35.0, model_uuid="uuid-u2", exported=False),  # not-exported
    ]

    res = audit_collision_3d(mesh, anchors=anchors, strict=False)
    no_mdl = {f.refs[0]: f for f in res.findings if f.code == "NO_3D_MODEL"}
    assert set(no_mdl.keys()) == {"TP1", "U2"}
    assert no_mdl["TP1"].metrics["reason"] == "no-model"
    assert no_mdl["U2"].metrics["reason"] == "not-exported"
    assert all(f.severity == "warning" for f in no_mdl.values())
    assert res.missing_model_refs == ["TP1"]
    assert res.not_exported_refs == ["U2"]
    assert res.total_components == 3
    assert res.covered_components == 1
    assert res.coverage_ratio == pytest.approx(1.0 / 3.0)
    assert res.verdict_status == "conditional"
    assert res.passed is True

    res_strict = audit_collision_3d(mesh, anchors=anchors, strict=True)
    assert all(f.severity == "error" for f in res_strict.findings if f.code == "NO_3D_MODEL")
    assert res_strict.verdict_status == "fail"
    assert res_strict.passed is False
    assert res_strict.error_count == 2


def test_anchors_from_board_and_json_serialization() -> None:
    """anchors_from_board skips DNP components and result.to_dict() is JSON-serializable."""
    board = BoardGeometry(
        name="demo",
        components=[
            Component(
                refdes="R1",
                component_id="c1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                model_3d=Model3DBinding(uuid="uuid-r1", title="0603"),
            ),
            Component(
                refdes="TP1",
                component_id="c2",
                layer="TopLayer",
                x_mm=20.0,
                y_mm=20.0,
                model_3d=None,
            ),
            Component(
                refdes="R_DNP",
                component_id="c3",
                layer="TopLayer",
                x_mm=30.0,
                y_mm=30.0,
                dnp=True,
                model_3d=None,
            ),
        ],
        pads=[
            Pad(
                refdes="R1",
                pin="1",
                net="N1",
                layer="TopLayer",
                x_mm=9.2,
                y_mm=10.0,
                width_mm=0.8,
                height_mm=0.9,
            ),
            Pad(
                refdes="R1",
                pin="2",
                net="N2",
                layer="TopLayer",
                x_mm=10.8,
                y_mm=10.0,
                width_mm=0.8,
                height_mm=0.9,
            ),
        ],
    )
    derived = anchors_from_board(board)
    assert [a.refdes for a in derived] == ["R1", "TP1"]
    assert len(derived[0].pad_boxes_mm) == 2

    mesh = _make_boxes_mesh(
        [
            (0.0, 0.0, 0.0, 40.0, 40.0, 1.6),
            (9.0, 9.5, 1.6, 11.0, 10.5, 2.2),
        ]
    )
    res = audit_collision_3d(mesh, board=board)
    assert res.verdict_status == "conditional"
    assert res.missing_model_refs == ["TP1"]

    payload = json.loads(json.dumps(res.to_dict()))
    assert payload["verdict_status"] == "conditional"
    assert payload["coverage_ratio"] == 0.5
    assert payload["board"]["top_z_mm"] == 1.6


def test_small_overlap_threshold_and_empty_mesh() -> None:
    """0.008 mm^3 triggers INTERSECTION; 0.0005 mm^3 triggers TOUCH; empty mesh is safe."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)

    # Overlap: 0.2 x 0.2 x 0.2 = 0.008 mm^3 > 0.001 -> INTERSECTION
    cube_b = (11.8, 11.8, 1.6, 13.8, 13.8, 1.8)
    res_inter = audit_collision_3d(
        _make_boxes_mesh([board_box, cube_a, cube_b]),
        anchors=[
            _make_anchor("A", 11.0, 11.0, half_pad=0.3),
            _make_anchor("B", 12.8, 12.8, half_pad=0.3),
        ],
    )
    inter = [f for f in res_inter.findings if f.code == "INTERSECTION"]
    assert len(inter) == 1
    assert inter[0].metrics["shared_volume_mm3"] == pytest.approx(0.008, rel=0.1)

    # Overlap: 0.05 x 0.1 x 0.1 = 0.0005 mm^3 <= 0.001 -> TOUCH
    cube_c = (11.95, 11.9, 1.6, 13.95, 13.9, 1.7)
    res_touch = audit_collision_3d(
        _make_boxes_mesh([board_box, cube_a, cube_c]),
        anchors=[
            _make_anchor("A", 11.0, 11.0, half_pad=0.3),
            _make_anchor("C", 12.95, 12.9, half_pad=0.3),
        ],
    )
    assert not [f for f in res_touch.findings if f.code == "INTERSECTION"]
    assert len([f for f in res_touch.findings if f.code == "TOUCH"]) == 1

    # Empty mesh with no anchors passes cleanly.
    empty_mesh = Mesh3DSnapshot(
        vertices=np.empty((0, 3), dtype=np.float64),
        faces=np.empty((0, 3), dtype=np.int64),
    )
    res_empty = audit_collision_3d(empty_mesh, anchors=[])
    assert res_empty.board is None
    assert res_empty.solids_count == 0
    assert res_empty.passed is True
    assert res_empty.verdict_status == "pass"


# ---------------------------------------------------------------------------
# Gate contract (run_collision_3d -> GateReport dict)
# ---------------------------------------------------------------------------


def test_run_collision_3d_gate_report_default_vs_strict() -> None:
    """Missing model + touch: default conditional (exit 0), strict fail (exit 1)."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)
    cube_b = (12.0, 10.2, 1.6, 14.0, 11.8, 3.2)
    mesh = _make_boxes_mesh([board_box, cube_a, cube_b])
    anchors = [
        _make_anchor("R1", 11.0, 11.0, half_pad=0.4),
        _make_anchor("R2", 13.0, 11.0, half_pad=0.4),
        _make_anchor("TP1", 30.0, 30.0, model_uuid=""),
    ]

    rep = run_collision_3d(mesh, anchors)
    assert rep["schema"] == "eprjphys-gate-collision/1"
    assert rep["runnable"] is True
    assert rep["ok"] is True
    assert rep["verdict"] == "conditional"
    codes = {(f["code"], f["severity"]) for f in rep["findings"]}
    assert codes == {("NO_3D_MODEL", "warning"), ("TOUCH", "warning")}
    assert rep["summary"]["coverage_ratio"] == pytest.approx(2.0 / 3.0, abs=1e-4)
    assert rep["summary"]["missing_no_model"] == 1
    assert rep["missing"] == ["TP1"]
    assert exit_code(rep) == 0
    json.dumps(rep)

    rep_strict = run_collision_3d(mesh, anchors, strict=True)
    assert rep_strict["verdict"] == "fail"
    assert rep_strict["ok"] is False
    assert all(f["severity"] == "error" for f in rep_strict["findings"])
    assert all(f.get("strict_promoted") for f in rep_strict["findings"])
    assert exit_code(rep_strict) == 1


def test_run_collision_3d_intersection_is_error_and_deterministic() -> None:
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    cube_a = (10.0, 10.0, 1.6, 12.0, 12.0, 3.6)
    cube_b = (11.0, 10.5, 1.6, 13.0, 12.5, 3.6)
    mesh = _make_boxes_mesh([board_box, cube_a, cube_b])
    anchors = [
        _make_anchor("C1", 11.0, 11.0, half_pad=0.4),
        _make_anchor("C2", 12.0, 11.5, half_pad=0.4),
    ]
    rep = run_collision_3d(mesh, anchors)
    inter = [f for f in rep["findings"] if f["code"] == "INTERSECTION"]
    assert len(inter) == 1
    assert inter[0]["severity"] == "error"
    assert inter[0]["refdes"] == ["C1", "C2"]
    assert "strict_promoted" not in inter[0]
    assert rep["verdict"] == "fail"
    assert rep["summary"]["intersections"] == 1
    assert rep["summary"]["coverage_ratio"] == 1.0
    assert run_collision_3d(mesh, anchors) == rep


def test_run_collision_3d_not_runnable_on_empty_mesh() -> None:
    empty = Mesh3DSnapshot(
        vertices=np.empty((0, 3), dtype=np.float64),
        faces=np.empty((0, 3), dtype=np.int64),
    )
    rep = run_collision_3d(empty, [])
    assert rep["runnable"] is False
    assert rep["verdict"] == "fail"
    assert exit_code(rep) == 2
    assert run_collision_3d(None, [])["runnable"] is False


def test_attribution_prefers_own_side_and_falls_back_without_pads() -> None:
    """Solid below the board maps to the bottom part even when a top part is nearer."""
    board_box = (0.0, 0.0, 0.0, 40.0, 40.0, 1.6)
    bottom_body = (9.0, 9.0, -1.0, 11.0, 11.0, 0.0)
    mesh = _make_boxes_mesh([board_box, bottom_body])
    anchors = [
        _make_anchor("U_TOP", 10.0, 10.0, layer="top"),
        _make_anchor("U_BOT", 10.3, 10.0, layer="bottom"),
    ]
    res = audit_collision_3d(mesh, anchors=anchors)
    assert res.mapped_components == {"U_BOT": [1]}

    # Anchor without pads uses a +-1.5 mm window around the origin.
    bare = Component3DAnchor(refdes="J1", layer="top", x_mm=10.0, y_mm=10.0, model_uuid="m")
    res_bare = audit_collision_3d(
        _make_boxes_mesh([board_box, (9.0, 9.0, 1.6, 11.0, 11.0, 2.6)]), anchors=[bare]
    )
    assert res_bare.mapped_components == {"J1": [1]}


def test_pad_rect_uses_pad_centres_like_reference() -> None:
    """Pad rect spans pad centres (+0.25 mm when narrower than 0.5 mm), then +0.8 mm."""
    from eprjphys.solvers.collision_3d import _anchor_expanded_rect

    anchor = Component3DAnchor(
        refdes="R1",
        layer="top",
        x_mm=10.0,
        y_mm=10.0,
        pad_boxes_mm=((8.8, 9.5, 9.6, 10.5), (10.4, 9.5, 11.2, 10.5)),
    )
    # Centres at x=9.2 / 10.8, y=10.0 -> y span 0 widened to [9.75, 10.25].
    rect = _anchor_expanded_rect(anchor, 0.8)
    assert rect == pytest.approx((8.4, 8.95, 11.6, 11.05))


def test_bottom_layer_aliases_map_to_bottom_side() -> None:
    from eprjphys.solvers.collision_3d import _normalize_side

    for name in ("bottom", "BottomLayer", "B.Cu", "b", "2"):
        assert _normalize_side(name) == "bottom"
    for name in ("top", "TopLayer", "F.Cu", "1"):
        assert _normalize_side(name) == "top"


@pytest.mark.parametrize("axis", [0, 1, 2, pytest.param(None, id="oblique")])
def test_bisected_cylinder_flush_caps_and_tangent_box(axis) -> None:
    def place(points):
        if axis is not None:
            return np.roll(points, axis, axis=1)
        # Two 3-4-5 rotations and a translation. The cap is no longer aligned
        # with the BVH axes, and grazing edges have floating-point roundoff.
        rotation = np.array([[0.8, -0.36, 0.48], [0.6, 0.48, -0.64], [0, 0.8, 0.6]])
        return points @ rotation.T + [-123.4, 135.2, 6.99]

    n = 64
    angles = np.arange(n) * (2 * np.pi / n)
    ring = np.column_stack((2 * np.cos(angles), 2 * np.sin(angles), np.zeros(n)))
    vertices = np.vstack([ring, ring + [0, 0, 4], [0, 0, 0], [0, 0, 4]])
    faces = []
    for i in range(n):
        j = (i + 1) % n
        faces.extend(((2 * n, j, i), (2 * n + 1, n + i, n + j), (i, j, n + j), (i, n + j, n + i)))
    cylinder = TriangleBVH(place(vertices), np.asarray(faces))
    for bounds, expected in [
        ((0, -3, 0, 4, 3, 4), (True, True)),
        # The cut coincides with the two generator edges next to the tangent.
        ((ring[1, 0], -3, 0, 4, 3, 4), (True, True)),
        ((2, -3, 0, 4, 3, 4), (False, True)),
        ((2.01, -3, 0, 4, 3, 4), (False, False)),
        ((-1, -1, 4, 3, 3, 5), (False, True)),
        ((-0.2, -0.2, 0.1, 0.2, 0.2, 3.9), (False, False)),
    ]:
        box = TriangleBVH(place(_make_box_verts(*bounds)), _BOX_TRIS)
        assert check_bvh_surface_intersection(box, cylinder) == expected
        assert check_bvh_surface_intersection(cylinder, box) == expected


def test_coplanar_triangle_contact_uses_in_plane_separating_axes() -> None:
    face = np.array([[0, 1, 2]])
    vertices = np.array([[0.0, 0, 0], [2, 0, 2], [0, 2, 2]])
    a = TriangleBVH(vertices, face)
    for shift, touch in [(0.25, True), (1, True), (1.1, False)]:
        b = TriangleBVH(vertices + [shift, shift, 2 * shift], face[:, ::-1])
        assert check_bvh_surface_intersection(a, b) == (False, touch)


def test_open_tilted_sheets_cannot_prove_shared_interior() -> None:
    # A +X parity ray through either open sheet has a single crossing.
    points = np.array([[0, 0, 0], [1, 1, 0], [2, 1, 1], [1, 0, 1], [1, 0.5, 0.5]])
    fan = np.array([[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]])
    a, b = TriangleBVH(points, fan), TriangleBVH(points, fan[:, ::-1])
    assert check_bvh_surface_intersection(a, b) == (False, True)


def test_stacked_coplanar_faces_are_touch_not_intersection() -> None:
    """A part resting on another (shared z plane, partial XY overlap) is a TOUCH only."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    lower = (10.0, 10.0, 1.6, 14.0, 14.0, 3.0)
    upper = (11.3, 11.3, 3.0, 15.3, 15.3, 4.0)
    mesh = _make_boxes_mesh([board_box, lower, upper])
    anchors = [
        _make_anchor("U1", 12.0, 12.0, half_pad=1.5),
        _make_anchor("U2", 13.3, 13.3, half_pad=1.5),
    ]
    rep = run_collision_3d(mesh, anchors)
    codes = sorted(f["code"] for f in rep["findings"])
    assert "INTERSECTION" not in codes
    assert "TOUCH" in codes
    assert rep["summary"]["intersections"] == 0


def test_gate_warnings_only_are_conditional_not_pass() -> None:
    """HEIGHT / OUT_OF_BOARD warnings keep the verdict conditional; strict fails."""
    board_box = (0.0, 0.0, 0.0, 30.0, 30.0, 1.6)
    floating = (5.0, 5.0, 3.0, 7.0, 7.0, 4.0)  # gap 1.4 mm > 0.8 mm
    overhang = (28.0, 10.0, 1.6, 32.5, 14.0, 4.0)
    mesh = _make_boxes_mesh([board_box, floating, overhang])
    anchors = [
        _make_anchor("U1", 6.0, 6.0),
        _make_anchor("J1", 29.0, 12.0, half_pad=1.0),
    ]
    rep = run_collision_3d(mesh, anchors)
    assert {f["code"] for f in rep["findings"]} == {"HEIGHT", "OUT_OF_BOARD"}
    height = next(f for f in rep["findings"] if f["code"] == "HEIGHT")
    assert height["severity"] == "warning"
    assert height["metrics"]["clearance_mm"] == pytest.approx(1.4, abs=1e-4)
    assert rep["verdict"] == "conditional"
    assert rep["summary"]["coverage_ratio"] == 1.0
    assert exit_code(rep) == 0

    res = audit_collision_3d(mesh, anchors=anchors)
    assert res.verdict_status == "conditional"

    rep_strict = run_collision_3d(mesh, anchors, strict=True)
    assert rep_strict["verdict"] == "fail"
    assert exit_code(rep_strict) == 1


def test_height_tolerance_boundaries() -> None:
    """Gap of -0.04 mm and +0.79 mm stay inside the reference [-0.05, 0.8] window."""
    board_box = (0.0, 0.0, 0.0, 50.0, 50.0, 1.6)
    slight_sink = (5.0, 5.0, 1.56, 7.0, 7.0, 3.0)
    slight_float = (15.0, 5.0, 2.39, 17.0, 7.0, 4.0)
    mesh = _make_boxes_mesh([board_box, slight_sink, slight_float])
    anchors = [_make_anchor("A", 6.0, 6.0), _make_anchor("B", 16.0, 6.0)]
    rep = run_collision_3d(mesh, anchors, strict=True)
    assert rep["findings"] == []
    assert rep["verdict"] == "pass"


def test_gate_without_placement_data_is_not_runnable() -> None:
    """A mesh with no anchors/board cannot be attributed: not runnable, not a silent pass."""
    mesh = _make_boxes_mesh([(0.0, 0.0, 0.0, 10.0, 10.0, 1.6), (2.0, 2.0, 1.6, 3.0, 3.0, 2.0)])
    rep = run_collision_3d(mesh, None)
    assert rep["runnable"] is False
    assert exit_code(rep) == 2

    # An explicit empty anchor list is runnable; stray solids become UNMAPPED warnings.
    rep_empty = run_collision_3d(mesh, [])
    assert rep_empty["runnable"] is True
    assert [f["code"] for f in rep_empty["findings"]] == ["UNMAPPED"]
    assert rep_empty["verdict"] == "conditional"


def test_non_finite_vertices_are_dropped_safely() -> None:
    mesh = _make_boxes_mesh([(0.0, 0.0, 0.0, 10.0, 10.0, 1.6), (2.0, 2.0, 1.6, 3.0, 3.0, 2.0)])
    verts = np.vstack([mesh.vertices, [[np.nan, 0.0, 0.0]]])
    faces = np.vstack([mesh.faces, [[0, 1, verts.shape[0] - 1]]])
    solids = segment_solids(Mesh3DSnapshot(vertices=verts, faces=faces))
    assert len(solids) == 2
