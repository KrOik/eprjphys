"""Tests for optional STEP reader, KiCad 3D model transforms, and 3D voxel FVM thermal coupling."""

from __future__ import annotations

import math
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from eprjphys.adapters.kicad_pcb import load_kicad_board, transform_kicad_model_vertices
from eprjphys.adapters.step_mesh_loader import (
    StepCadExtraRequiredError,
    _triangulate_planar_polygon,
    load_step_solids,
)
from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad, StackupLayer
from eprjphys.orchestration.thermal_study import prepare_thermal_3d_solids
from eprjphys.solvers.collision_3d import (
    BoardSurface3D,
    Solid3D,
    _signed_tetrahedral_volume,
    check_solid_manifold,
)
from eprjphys.solvers.thermal_3d_mesh_voxel import (
    Solid3DThermalSpec,
    SolidMaterialProps,
    TimInterfaceSpec,
    resolve_solid_material,
)
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalEdgeClamp,
    ThermalLayerSpec,
    ThermalMaterialProps,
    build_thermal_material_props,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
    solve_transient_thermal_25d,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Helpers for synthetic closed boxes & STEP / OBJ fixtures
# ---------------------------------------------------------------------------


def _make_box_solid(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    name: str = "",
    color_rgb: tuple[float, float, float] | None = None,
    material_tag: str = "",
    refdes: str = "",
    solid_id: int = 0,
    open_top: bool = False,
) -> Solid3D:
    verts = np.array(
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
    faces_list = [
        (0, 2, 1), (0, 3, 2),  # -z
        (0, 1, 5), (0, 5, 4),  # -y
        (1, 2, 6), (1, 6, 5),  # +x
        (2, 3, 7), (2, 7, 6),  # +y
        (3, 0, 4), (3, 4, 7),  # -x
    ]
    if not open_top:
        faces_list.extend([(4, 5, 6), (4, 6, 7)])  # +z
    faces = np.array(faces_list, dtype=np.int64)
    is_mf, _, _ = check_solid_manifold(verts, faces)
    return Solid3D(
        solid_id=solid_id,
        vertices=verts,
        faces=faces,
        aabb_min=(x0, y0, z0),
        aabb_max=(x1, y1, z1),
        xy_area_mm2=(x1 - x0) * (y1 - y0),
        signed_volume_mm3=_signed_tetrahedral_volume(verts, faces),
        name=name,
        color_rgb=color_rgb,
        material_tag=material_tag,
        refdes=refdes,
        is_manifold=is_mf,
    )


def _step_box_entities(
    eid_start: int,
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    solid_name: str,
    rgb: tuple[float, float, float] | None = None,
) -> tuple[list[str], int, int]:
    """Emit ISO 10303-21 MANIFOLD_SOLID_BREP entities for an axis-aligned box."""
    lines: list[str] = []
    cur = eid_start

    def _add(body: str) -> int:
        nonlocal cur
        eid = cur
        cur += 1
        lines.append(f"#{eid} = {body};")
        return eid

    pts_coords = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    pt_ids = [_add(f"CARTESIAN_POINT('',({x},{y},{z}))") for x, y, z in pts_coords]

    # 6 box faces with outward CCW vertex loops
    quads = [
        ((0, 3, 2, 1), (0.0, 0.0, -1.0)),  # -z
        ((4, 5, 6, 7), (0.0, 0.0, 1.0)),   # +z
        ((0, 1, 5, 4), (0.0, -1.0, 0.0)),  # -y
        ((1, 2, 6, 5), (1.0, 0.0, 0.0)),   # +x
        ((2, 3, 7, 6), (0.0, 1.0, 0.0)),   # +y
        ((3, 0, 4, 7), (-1.0, 0.0, 0.0)),  # -x
    ]
    face_ids: list[int] = []
    for quad, normal in quads:
        loop_refs = ",".join(f"#{pt_ids[i]}" for i in quad)
        pl_id = _add(f"POLY_LOOP('',({loop_refs}))")
        fb_id = _add(f"FACE_OUTER_BOUND('',#{pl_id},.T.)")
        n_dir = _add(f"DIRECTION('',({normal[0]},{normal[1]},{normal[2]}))")
        ax_id = _add(f"AXIS2_PLACEMENT_3D('',#{pt_ids[quad[0]]},#{n_dir},$)")
        plane_id = _add(f"PLANE('',#{ax_id})")
        face_ids.append(_add(f"ADVANCED_FACE('',(#{fb_id}),#{plane_id},.T.)"))

    shell_id = _add(f"CLOSED_SHELL('',({','.join(f'#{fid}' for fid in face_ids)}))")
    brep_id = _add(f"MANIFOLD_SOLID_BREP('{solid_name}',#{shell_id})")

    if rgb is not None:
        col_id = _add(f"COLOUR_RGB('',{rgb[0]},{rgb[1]},{rgb[2]})")
        fasc_id = _add(f"FILL_AREA_STYLE_COLOUR('',#{col_id})")
        fas_id = _add(f"FILL_AREA_STYLE('',(#{fasc_id}))")
        ssfa_id = _add(f"SURFACE_STYLE_FILL_AREA(#{fas_id})")
        sss_id = _add(f"SURFACE_SIDE_STYLE('',(#{ssfa_id}))")
        ssu_id = _add(f"SURFACE_STYLE_USAGE(.BOTH.,#{sss_id})")
        psa_id = _add(f"PRESENTATION_STYLE_ASSIGNMENT((#{ssu_id}))")
        _add(f"STYLED_ITEM('',(#{psa_id}),#{brep_id})")

    return lines, brep_id, cur


def _build_step_assembly(schema_name: str) -> bytes:
    """Build a multi-material ISO 10303-21 STEP assembly with NAUO transform."""
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('EprjPhys test assembly'),'2;1');",
        "FILE_NAME('assembly.step','2026-01-01T00:00:00',(''),(''),'','','');",
        f"FILE_SCHEMA(('{schema_name}'));",
        "ENDSEC;",
        "DATA;",
    ]
    cur = 1

    def _add(body: str) -> int:
        nonlocal cur
        eid = cur
        cur += 1
        lines.append(f"#{eid} = {body};")
        return eid

    # Root assembly PRODUCT_DEFINITION
    pd_root = _add("PRODUCT_DEFINITION('MOSFET_ASSY','',$,$)")
    pds_root = _add(f"PRODUCT_DEFINITION_SHAPE('','',#{pd_root})")
    rep_root = _add("SHAPE_REPRESENTATION('root',(),$)")
    _add(f"SHAPE_DEFINITION_REPRESENTATION(#{pds_root},#{rep_root})")

    # Child 1: Copper slug at local (0..4, 0..4, 0..1), translated to (10, 20, 0) via NAUO
    slug_lines, slug_brep, cur = _step_box_entities(
        cur, 0.0, 0.0, 0.0, 4.0, 4.0, 1.0, solid_name="copper_slug", rgb=(0.85, 0.45, 0.20)
    )
    lines.extend(slug_lines)
    pd_slug = _add("PRODUCT_DEFINITION('slug_part','',$,$)")
    pds_slug = _add(f"PRODUCT_DEFINITION_SHAPE('','',#{pd_slug})")
    rep_slug = _add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('slug_rep',(#{slug_brep}),$)")
    _add(f"SHAPE_DEFINITION_REPRESENTATION(#{pds_slug},#{rep_slug})")

    nauo_slug = _add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','U1_SLUG','',#{pd_root},#{pd_slug},$)")
    pds_nauo1 = _add(f"PRODUCT_DEFINITION_SHAPE('','',#{nauo_slug})")
    p0 = _add("CARTESIAN_POINT('',(0.0,0.0,0.0))")
    p1 = _add("CARTESIAN_POINT('',(10.0,20.0,0.0))")
    dz = _add("DIRECTION('',(0.0,0.0,1.0))")
    dx = _add("DIRECTION('',(1.0,0.0,0.0))")
    ax0 = _add(f"AXIS2_PLACEMENT_3D('',#{p0},#{dz},#{dx})")
    ax1 = _add(f"AXIS2_PLACEMENT_3D('',#{p1},#{dz},#{dx})")
    tr1 = _add(f"ITEM_DEFINED_TRANSFORMATION('','',#{ax0},#{ax1})")
    rr1 = _add(f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION('','',#{rep_slug},#{rep_root},#{tr1})")
    _add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{rr1},#{pds_nauo1})")

    # Child 2: Epoxy mold body at local (0..6, 0..6, 0..2), translated to (9, 19, 1) via NAUO
    mold_lines, mold_brep, cur = _step_box_entities(
        cur, 0.0, 0.0, 0.0, 6.0, 6.0, 2.0, solid_name="epoxy_mold", rgb=(0.12, 0.12, 0.12)
    )
    lines.extend(mold_lines)
    pd_mold = _add("PRODUCT_DEFINITION('mold_part','',$,$)")
    pds_mold = _add(f"PRODUCT_DEFINITION_SHAPE('','',#{pd_mold})")
    rep_mold = _add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('mold_rep',(#{mold_brep}),$)")
    _add(f"SHAPE_DEFINITION_REPRESENTATION(#{pds_mold},#{rep_mold})")

    nauo_mold = _add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('2','U1_MOLD','',#{pd_root},#{pd_mold},$)")
    pds_nauo2 = _add(f"PRODUCT_DEFINITION_SHAPE('','',#{nauo_mold})")
    p2 = _add("CARTESIAN_POINT('',(9.0,19.0,1.0))")
    ax2 = _add(f"AXIS2_PLACEMENT_3D('',#{p2},#{dz},#{dx})")
    tr2 = _add(f"ITEM_DEFINED_TRANSFORMATION('','',#{ax0},#{ax2})")
    rr2 = _add(f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION('','',#{rep_mold},#{rep_root},#{tr2})")
    _add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{rr2},#{pds_nauo2})")

    lines.extend(["ENDSEC;", "END-ISO-10303-21;"])
    return "\n".join(lines).encode("utf-8")


# ---------------------------------------------------------------------------
# 1. Dependency guardrail & STEP AP203/AP214/AP242 tests
# ---------------------------------------------------------------------------


def test_pyproject_cad_extra_and_clean_core_deps() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    core_deps = [d.lower() for d in data["project"]["dependencies"]]
    assert not any("ocp" in d or "cadquery" in d or "opencascade" in d for d in core_deps)
    opt_deps = data["project"]["optional-dependencies"]
    assert "cad" in opt_deps
    assert any("ocp" in d.lower() for d in opt_deps["cad"])


@pytest.mark.parametrize(
    ("schema_literal", "expected_schema"),
    [
        ("CONFIG_CONTROL_DESIGN", "AP203"),
        ("AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }", "AP214"),
        ("AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }", "AP242"),
    ],
)
def test_step_loader_ap203_ap214_ap242_deterministic_assembly(
    schema_literal: str,
    expected_schema: str,
) -> None:
    raw = _build_step_assembly(schema_literal)
    res1 = load_step_solids(raw, prefer_ocp=False)
    res2 = load_step_solids(raw, prefer_ocp=False)

    assert res1.schema == expected_schema
    assert res1.warnings == []
    assert len(res1.solids) == 2
    # Deterministic ordering: larger XY area (6x6 mold) first, then 4x4 copper slug
    assert [s.name for s in res1.solids] == [s.name for s in res2.solids]
    assert [s.solid_id for s in res1.solids] == [0, 1]

    mold, slug = res1.solids[0], res1.solids[1]
    assert "mold" in mold.name.lower()
    assert "slug" in slug.name.lower()
    assert mold.is_manifold and slug.is_manifold
    assert math.isclose(mold.volume_mm3, 6.0 * 6.0 * 2.0, rel_tol=1e-6)
    assert math.isclose(slug.volume_mm3, 4.0 * 4.0 * 1.0, rel_tol=1e-6)
    # Verify NAUO transforms applied accurately
    assert np.allclose(mold.aabb_min, (9.0, 19.0, 1.0), atol=1e-6)
    assert np.allclose(mold.aabb_max, (15.0, 25.0, 3.0), atol=1e-6)
    assert np.allclose(slug.aabb_min, (10.0, 20.0, 0.0), atol=1e-6)
    assert np.allclose(slug.aabb_max, (14.0, 24.0, 1.0), atol=1e-6)

    # Material resolution from name/color
    assert resolve_solid_material(slug).k_w_per_mk == pytest.approx(385.0)
    assert resolve_solid_material(mold).k_w_per_mk == pytest.approx(0.8)


def test_step_loader_curved_brep_requires_cad_extra_without_ocp() -> None:
    curved_step = b"""ISO-10303-21;
HEADER;
FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF'));
ENDSEC;
DATA;
#1 = CARTESIAN_POINT('',(0.,0.,0.));
#2 = DIRECTION('',(0.,0.,1.));
#3 = DIRECTION('',(1.,0.,0.));
#4 = AXIS2_PLACEMENT_3D('',#1,#2,#3);
#5 = CYLINDRICAL_SURFACE('',#4,2.0);
#6 = ADVANCED_FACE('',(),#5,.T.);
#7 = CLOSED_SHELL('',(#6));
#8 = MANIFOLD_SOLID_BREP('cyl',#7);
ENDSEC;
END-ISO-10303-21;
"""
    with pytest.raises(StepCadExtraRequiredError, match=r"eprjphys\[cad\]"):
        load_step_solids(curved_step, prefer_ocp=False)


def test_step_loader_ocp_backend_traversal_with_mock_ocp() -> None:
    """Verify the OpenCASCADE XCAF traversal path using a lightweight mock OCP module."""
    box = _make_box_solid(1.0, 2.0, 0.0, 5.0, 6.0, 2.0, name="heatsink_al")

    class _Pt:  # noqa: N801
        def __init__(self, xyz):
            self._xyz = xyz

        def Transformed(self, _trsf):  # noqa: N802
            return self

        def X(self):  # noqa: N802
            return self._xyz[0]

        def Y(self):  # noqa: N802
            return self._xyz[1]

        def Z(self):  # noqa: N802
            return self._xyz[2]

    class _Tri:
        def __init__(self, a, b, c):
            self._t = (a, b, c)

        def Get(self):  # noqa: N802
            return self._t

    class _Triangulation:
        def NbNodes(self):  # noqa: N802
            return len(box.vertices)

        def Node(self, i):  # noqa: N802
            return _Pt(box.vertices[i - 1])

        def NbTriangles(self):  # noqa: N802
            return len(box.faces)

        def Triangle(self, i):  # noqa: N802
            f = box.faces[i - 1]
            return _Tri(int(f[0]) + 1, int(f[1]) + 1, int(f[2]) + 1)

    class _Loc:
        def Multiplied(self, _other):  # noqa: N802
            return self

        def Transformation(self):  # noqa: N802
            return None

    class _Shape:
        def IsNull(self):  # noqa: N802
            return False

        def Moved(self, _loc):  # noqa: N802
            return self

        def Orientation(self):  # noqa: N802
            return 0

    class _Label:
        def FindAttribute(self, _gid, attr):  # noqa: N802
            attr._val = "al_heatsink"
            return True

    class _Seq:
        def __init__(self, items=()):
            self._items = list(items)

        def Length(self):  # noqa: N802
            return len(self._items)

        def Value(self, i):  # noqa: N802
            return self._items[i - 1]

    class _NameAttr:
        def __init__(self):
            self._val = ""

        @staticmethod
        def GetID_s():  # noqa: N802
            return "name_id"

        def Get(self):  # noqa: N802
            return SimpleNamespace(ToExtString=lambda: self._val)

    class _Color:
        def Red(self):  # noqa: N802
            return 0.75

        def Green(self):  # noqa: N802
            return 0.75

        def Blue(self):  # noqa: N802
            return 0.75

    class _ShapeTool:
        @staticmethod
        def GetLocation_s(_lbl):  # noqa: N802
            return _Loc()

        @staticmethod
        def IsReference_s(_lbl):  # noqa: N802
            return False

        @staticmethod
        def IsAssembly_s(_lbl):  # noqa: N802
            return False

        @staticmethod
        def GetShape_s(_lbl):  # noqa: N802
            return _Shape()

        def GetFreeShapes(self, seq):  # noqa: N802
            seq._items = [_Label()]

    class _ColorTool:
        def GetColor(self, _lbl, _ctype, _col):  # noqa: N802
            return True

    class _Reader:
        def SetColorMode(self, _v):  # noqa: N802
            pass

        def SetNameMode(self, _v):  # noqa: N802
            pass

        def SetPropsMode(self, _v):  # noqa: N802
            pass

        def ReadFile(self, _path):  # noqa: N802
            return 1

        def Transfer(self, _doc):  # noqa: N802
            return True

    class _Explorer:
        def __init__(self, shape, _kind):
            self._items = [shape]
            self._idx = 0

        def More(self):  # noqa: N802
            return self._idx < len(self._items)

        def Current(self):  # noqa: N802
            return self._items[self._idx]

        def Next(self):  # noqa: N802
            self._idx += 1

    fake_ocp = SimpleNamespace(
        STEPCAFControl=SimpleNamespace(STEPCAFControl_Reader=_Reader),
        XCAFDoc=SimpleNamespace(
            XCAFDoc_DocumentTool=SimpleNamespace(
                ShapeTool_s=lambda _m: _ShapeTool(),
                ColorTool_s=lambda _m: _ColorTool(),
            ),
            XCAFDoc_ColorSurf=1,
            XCAFDoc_ColorGen=2,
            XCAFDoc_ColorCurv=3,
        ),
        TDocStd=SimpleNamespace(TDocStd_Document=lambda _s: SimpleNamespace(Main=lambda: None)),
        TCollection=SimpleNamespace(TCollection_ExtendedString=lambda s: s),
        TDF=SimpleNamespace(TDF_Label=_Label, TDF_LabelSequence=_Seq),
        TDataStd=SimpleNamespace(TDataStd_Name=_NameAttr),
        Quantity=SimpleNamespace(Quantity_Color=_Color),
        BRep=SimpleNamespace(BRep_Tool=SimpleNamespace(Triangulation_s=lambda _f, _l: _Triangulation())),
        BRepMesh=SimpleNamespace(BRepMesh_IncrementalMesh=lambda *args: None),
        TopAbs=SimpleNamespace(TopAbs_FACE=1, TopAbs_SOLID=2, TopAbs_REVERSED=99),
        TopExp=SimpleNamespace(TopExp_Explorer=_Explorer),
        TopLoc=SimpleNamespace(TopLoc_Location=_Loc),
        TopoDS=SimpleNamespace(TopoDS=SimpleNamespace(Face_s=lambda s: s)),
        IFSelect=SimpleNamespace(IFSelect_RetDone=1),
    )

    res = load_step_solids(
        b"ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('AP242'));\nENDSEC;\nDATA;\nENDSEC;\n",
        _ocp_module=fake_ocp,
    )
    assert res.backend == "ocp"
    assert res.schema == "AP242"
    assert len(res.solids) == 1
    assert res.solids[0].name == "al_heatsink"
    assert res.solids[0].color_rgb == (0.75, 0.75, 0.75)
    assert resolve_solid_material(res.solids[0]).k_w_per_mk == pytest.approx(205.0)


# ---------------------------------------------------------------------------
# 2. KiCad (model ...) parsing & canonical Y-up transform tests
# ---------------------------------------------------------------------------


def test_kicad_footprint_model_parsing_and_transform(tmp_path: Path) -> None:
    pcb_text = """(kicad_pcb (version 20240108) (generator pcbnew)
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1)))
  (footprint "Package_TO_SOT_SMD:TO-252-2" (layer "F.Cu")
    (at 20 10 90)
    (property "Reference" "Q1")
    (property "Value" "IRLR7843")
    (pad "1" smd rect (at 0 0) (size 4 4) (layers "F.Cu"))
    (model "${KICAD8_3DMODEL_DIR}/Package_TO_SOT_SMD.3dshapes/TO-252-2.step"
      (offset (xyz 1.0 2.0 0.5))
      (scale (xyz 1 1 2))
      (rotate (xyz 0 0 0))
    )
  )
  (footprint "Package_SO:SOIC-8" (layer "B.Cu")
    (at 10 15 0)
    (property "Reference" "U2")
    (property "Value" "LM358")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "B.Cu"))
    (model "${KICAD8_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8.step"
      (offset (xyz 0 0 0))
      (scale (xyz 1 1 1))
      (rotate (xyz 0 0 0))
    )
  )
)
"""
    pcb_file = tmp_path / "model_test.kicad_pcb"
    pcb_file.write_text(pcb_text, encoding="utf-8")
    board = load_kicad_board(pcb_file)
    comps = {c.refdes: c for c in board.components}

    q1 = comps["Q1"]
    assert q1.model_3d is not None
    assert q1.model_3d.title == "TO-252-2"
    assert q1.model_3d.path.endswith("TO-252-2.step")
    assert q1.model_3d.offset_mm == (1.0, 2.0, 0.5)
    assert q1.model_3d.scale == (1.0, 1.0, 2.0)
    assert q1.model_3d.rotate_deg == (0.0, 0.0, 0.0)

    # Verify top-side transform: local (0, 0, 1) -> scale (0, 0, 2) -> offset (1, 2, 2.5)
    # -> rot +90 deg CCW -> (-2, 1, 2.5) -> translate (20, -10, 0) -> (18, -9, 2.5)
    pt_top = transform_kicad_model_vertices(
        [[0.0, 0.0, 1.0]], q1, board_top_z_mm=0.0, board_bottom_z_mm=-1.6
    )
    assert np.allclose(pt_top[0], (18.0, -9.0, 2.5), atol=1e-6)

    # Verify bottom-side flip: local (1, 0, 1) -> flip 180 about Y -> (-1, 0, -1)
    # -> translate (10, -15, -1.6) -> (9, -15, -2.6)
    u2 = comps["U2"]
    assert u2.model_3d is not None
    pt_bot = transform_kicad_model_vertices(
        [[1.0, 0.0, 1.0]], u2, board_top_z_mm=0.0, board_bottom_z_mm=-1.6
    )
    assert np.allclose(pt_bot[0], (9.0, -15.0, -2.6), atol=1e-6)


# ---------------------------------------------------------------------------
# 3. Measured exterior area replaces h_pkg_mm heuristic
# ---------------------------------------------------------------------------


def test_measured_3d_solid_area_replaces_h_pkg_heuristic() -> None:
    board = BoardGeometry(
        name="test_board",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=(
            StackupLayer(name="TopLayer", kind="copper", thickness_m=35e-6, index=0),
            StackupLayer(name="Core", kind="dielectric", thickness_m=1.53e-3, index=1),
            StackupLayer(name="BottomLayer", kind="copper", thickness_m=35e-6, index=2),
        ),
        components=(
            Component(
                refdes="U1",
                component_id="c1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                footprint="QFN-16",
                footprint_name="QFN-16",
            ),
        ),
        pads=(
            Pad(
                refdes="U1",
                pin="1",
                net="GND",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                width_mm=3.0,
                height_mm=3.0,
            ),
        ),
    )
    # Baseline without 3D solids uses h_pkg_mm heuristic
    src_base = extract_device_heat_sources_from_board(board, device_powers={"U1": 1.0})
    assert len(src_base) == 1
    assert src_base[0].body_area_mm2 is not None

    # Tall 6x6x5 mm 3D heatsink/package on top of board z=0:
    # Exposed area = top (36) + 4 sides (4 * 6 * 5 = 120) = 156 mm^2 (bottom on PCB excluded)
    tall_solid = _make_box_solid(7.0, 7.0, 0.0, 13.0, 13.0, 5.0, name="U1_body")
    board_surf = BoardSurface3D(
        solid_id=99,
        aabb_min=(0.0, 0.0, -1.6),
        aabb_max=(20.0, 20.0, 0.0),
        top_z_mm=0.0,
        bottom_z_mm=-1.6,
        xy_area_mm2=400.0,
    )
    src_3d = extract_device_heat_sources_from_board(
        board,
        device_powers={"U1": 1.0},
        solids_by_refdes={"U1": [tall_solid]},
        board_surface=board_surf,
    )
    assert len(src_3d) == 1
    assert src_3d[0].body_area_mm2 == pytest.approx(156.0, rel=1e-6)
    assert src_3d[0].body_area_mm2 != pytest.approx(src_base[0].body_area_mm2)


# ---------------------------------------------------------------------------
# 4. Analytical Benchmark 1: Composite 2-layer package block + base TIM (<2%)
# ---------------------------------------------------------------------------


def test_analytical_benchmark_composite_package_block_within_2pct() -> None:
    """Two stacked layers (k1, k2) + base TIM R_tim = t/(k*A) + R_c vs exact Fourier solution."""
    dx_mm = 1.0
    xs = np.arange(0.5, 10.0, dx_mm)
    ys = np.arange(0.5, 10.0, dx_mm)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0)]

    # Clamp entire PCB surface to T_pcb = 25.0 C so the 3D block sees an exact isothermal base.
    clamps = [
        ThermalEdgeClamp(
            start_mm=(0.0, 5.0),
            end_mm=(10.0, 5.0),
            strip_width_mm=6.0,
            temperature_c=25.0,
        )
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=1e-6,
        h_conv_bottom_w_per_m2k=1e-6,
        include_radiation=False,
    )

    # 4mm x 4mm block centered at (5, 5), stacked Z: [0, 1] mm (k1=2.0) and [1, 2] mm (k2=10.0)
    a_m2 = 4e-3 * 4e-3
    l1_m, k1 = 1.0e-3, 2.0
    l2_m, k2 = 1.0e-3, 10.0
    t_tim_mm, k_tim, r_c = 0.2, 2.0, 1.5
    power_w = 2.0

    layer1 = _make_box_solid(3.0, 3.0, 0.0, 7.0, 7.0, 1.0, name="layer1", solid_id=0)
    layer2 = _make_box_solid(3.0, 3.0, 1.0, 7.0, 7.0, 2.0, name="layer2", solid_id=1)

    spec = Solid3DThermalSpec(
        solids=(layer1, layer2),
        refdes="U_COMP",
        power_w=power_w,
        tim=TimInterfaceSpec(thickness_mm=t_tim_mm, k_w_per_mk=k_tim, contact_resistance_k_per_w=r_c),
        material_overrides={
            "layer1": SolidMaterialProps("layer1", k_w_per_mk=k1, rho_cp_j_per_m3k=2.0e6),
            "layer2": SolidMaterialProps("layer2", k_w_per_mk=k2, rho_cp_j_per_m3k=2.0e6),
        },
        target_voxel_mm=0.25,
        adiabatic_exterior=True,
        heat_injection_mode="top_layer",
    )

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=25.0,
        materials=mats,
        edge_clamps=clamps,
        solid_3d_specs=(spec,),
    )

    r_tim = (t_tim_mm * 1e-3) / (k_tim * a_m2) + r_c
    r_1 = l1_m / (k1 * a_m2)
    r_2 = l2_m / (k2 * a_m2)
    dt_analytical = power_w * (r_tim + r_1 + r_2)

    assert len(res.solid_3d_results) == 1
    dt_sim = res.solid_3d_results[0].peak_temp_c - 25.0
    rel_err = abs(dt_sim - dt_analytical) / dt_analytical
    assert rel_err < 0.02, f"Composite block error {rel_err:.4%} >= 2% (sim={dt_sim:.4f}, exact={dt_analytical:.4f})"
    assert res.heat_balance_error_w < 1e-6


# ---------------------------------------------------------------------------
# 5. Analytical Benchmark 2: Copper slug + epoxy mold parallel-series (<2%)
# ---------------------------------------------------------------------------


def test_analytical_benchmark_copper_slug_plus_epoxy_mold_within_2pct() -> None:
    """Copper slug (k=385) embedded in epoxy mold (k=0.8) vs analytical parallel-series benchmark."""
    dx_mm = 1.0
    xs = np.arange(0.5, 10.0, dx_mm)
    ys = np.arange(0.5, 10.0, dx_mm)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0)]
    clamps = [
        ThermalEdgeClamp(
            start_mm=(0.0, 5.0),
            end_mm=(10.0, 5.0),
            strip_width_mm=6.0,
            temperature_c=25.0,
        )
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=1e-6,
        h_conv_bottom_w_per_m2k=1e-6,
        include_radiation=False,
    )

    # Parallel region z=[0, 2] mm:
    #   Outer epoxy mold: 4x4x2 mm (k=0.8 W/mK)
    #   Embedded copper slug: 2x2x2 mm (k=385 W/mK)
    # Isothermal spreader z=[2, 2.25] mm + series encapsulant z=[2.25, 3.25] mm (k=5.0 W/mK)
    # + thin silicon die z=[3.25, 3.50] mm (k=148 W/mK) where volumetric heat is injected.
    mold = _make_box_solid(3.0, 3.0, 0.0, 7.0, 7.0, 2.0, name="epoxy_mold", solid_id=0)
    slug = _make_box_solid(4.0, 4.0, 0.0, 6.0, 6.0, 2.0, name="copper_slug", solid_id=1)
    spreader = _make_box_solid(3.0, 3.0, 2.0, 7.0, 7.0, 2.25, name="iso_spreader", solid_id=2)
    series_cap = _make_box_solid(3.0, 3.0, 2.25, 7.0, 7.0, 3.25, name="series_layer", solid_id=3)
    die = _make_box_solid(3.0, 3.0, 3.25, 7.0, 7.0, 3.50, name="silicon_die", solid_id=4)

    power_w = 5.0
    k_series = 5.0
    l_series_m = 1.0e-3

    overrides = {
        "iso_spreader": SolidMaterialProps("iso_spreader", k_w_per_mk=1.0e5, rho_cp_j_per_m3k=3.0e6),
        "series_layer": SolidMaterialProps("series_layer", k_w_per_mk=k_series, rho_cp_j_per_m3k=2.0e6),
    }

    spec_slug = Solid3DThermalSpec(
        solids=(mold, slug, spreader, series_cap, die),
        refdes="Q_SLUG",
        power_w=power_w,
        material_overrides=overrides,
        target_voxel_mm=0.25,
        adiabatic_exterior=True,
        heat_injection_mode="die_or_body",
    )
    res_slug = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=25.0,
        materials=mats,
        edge_clamps=clamps,
        solid_3d_specs=(spec_slug,),
    )

    # Exact parallel-series analytical thermal resistance:
    # R_parallel = H / (k_cu * A_slug + k_mold * A_mold)
    # R_series = L_series / (k_series * A_tot)
    a_tot = 4e-3 * 4e-3
    a_slug = 2e-3 * 2e-3
    a_mold = a_tot - a_slug
    h_m = 2.0e-3
    r_parallel = h_m / (385.0 * a_slug + 0.8 * a_mold)
    r_series = l_series_m / (k_series * a_tot)
    dt_analytical = power_w * (r_parallel + r_series)

    dt_sim = res_slug.solid_3d_results[0].peak_temp_c - 25.0
    rel_err = abs(dt_sim - dt_analytical) / dt_analytical
    assert rel_err < 0.02, f"Slug+mold error {rel_err:.4%} >= 2% (sim={dt_sim:.4f}, exact={dt_analytical:.4f})"

    # Compare against all-mold (no copper slug): copper slug must drastically reduce peak rise
    spec_mold_only = Solid3DThermalSpec(
        solids=(mold, spreader, series_cap, die),
        refdes="Q_MOLD",
        power_w=power_w,
        material_overrides=overrides,
        target_voxel_mm=0.25,
        adiabatic_exterior=True,
        heat_injection_mode="die_or_body",
    )
    res_mold = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=25.0,
        materials=mats,
        edge_clamps=clamps,
        solid_3d_specs=(spec_mold_only,),
    )
    assert res_slug.solid_3d_results[0].peak_temp_c < res_mold.solid_3d_results[0].peak_temp_c - 50.0


# ---------------------------------------------------------------------------
# 6. Shared 3D heatsink spanning two packages transfers heat laterally
# ---------------------------------------------------------------------------


def test_shared_3d_heatsink_transfers_heat_laterally_between_packages() -> None:
    dx_mm = 1.0
    xs = np.arange(0.5, 24.0, dx_mm)
    ys = np.arange(0.5, 12.0, dx_mm)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.05, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.05, z_mm=-1.6),
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=12.0,
        h_conv_bottom_w_per_m2k=8.0,
        include_radiation=True,
    )

    # U1 at x=[4, 8], y=[4, 8], z=[0, 2] (powered 3 W); U2 at x=[16, 20], y=[4, 8], z=[0, 2] (0 W)
    u1_solid = _make_box_solid(4.0, 4.0, 0.0, 8.0, 8.0, 2.0, name="U1_copper_slug", solid_id=0)
    u2_solid = _make_box_solid(16.0, 4.0, 0.0, 20.0, 8.0, 2.0, name="U2_copper_slug", solid_id=1)
    # Shared aluminum heatsink spanning x=[4, 20], y=[4, 8], z=[2, 5]
    hs_solid = _make_box_solid(4.0, 4.0, 2.0, 20.0, 8.0, 5.0, name="shared_aluminum_heatsink", solid_id=2)

    spec_u1 = Solid3DThermalSpec(solids=(u1_solid,), refdes="U1", power_w=3.0, target_voxel_mm=1.0)
    spec_u2 = Solid3DThermalSpec(solids=(u2_solid,), refdes="U2", power_w=0.0, target_voxel_mm=1.0)
    spec_hs = Solid3DThermalSpec(solids=(hs_solid,), refdes="HS1", power_w=0.0, target_voxel_mm=1.0)

    res_isolated = solve_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm,
        ambient_temp_c=25.0, materials=mats, solid_3d_specs=(spec_u1, spec_u2),
    )
    res_shared = solve_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm,
        ambient_temp_c=25.0, materials=mats, solid_3d_specs=(spec_u1, spec_u2, spec_hs),
    )

    iso_map = {r.refdes: r for r in res_isolated.solid_3d_results}
    sh_map = {r.refdes: r for r in res_shared.solid_3d_results}

    # Shared heatsink cools U1 and heats U2 laterally through the coupled sparse matrix!
    assert sh_map["U1"].peak_temp_c < iso_map["U1"].peak_temp_c - 10.0
    assert sh_map["U2"].mean_temp_c > iso_map["U2"].mean_temp_c + 10.0
    assert res_shared.heat_balance_error_w < 1e-5


# ---------------------------------------------------------------------------
# 7. Guardrails: non-manifold fallback, voxel cap, OBJ bridge, transient, baseline
# ---------------------------------------------------------------------------


def test_non_manifold_solid_emits_warning_and_falls_back_to_2r() -> None:
    dx_mm = 1.0
    xs = np.arange(0.5, 10.0, dx_mm)
    ys = np.arange(0.5, 10.0, dx_mm)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0)]

    open_box = _make_box_solid(3.0, 3.0, 0.0, 7.0, 7.0, 2.0, name="open_shell", open_top=True)
    assert not open_box.is_manifold

    hs_2r = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(5.0, 5.0, 4.0, 4.0),
        power_w=1.5,
        theta_jb_c_per_w=15.0,
        theta_jc_c_per_w=10.0,
    )
    bad_spec = Solid3DThermalSpec(solids=(open_box,), refdes="U1", power_w=1.5)

    res = solve_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm,
        heat_sources=(hs_2r,), solid_3d_specs=(bad_spec,),
    )
    assert any("non-manifold" in w.lower() for w in res.solid_3d_warnings)
    assert len(res.solid_3d_results) == 0
    assert len(res.device_results) == 1
    assert res.device_results[0].model_kind == "2r"
    assert res.device_results[0].junction_temp_c is not None
    assert res.device_results[0].junction_temp_c > 25.0


def test_voxel_node_cap_enforced() -> None:
    dx_mm = 1.0
    xs = np.arange(0.5, 12.0, dx_mm)
    ys = np.arange(0.5, 12.0, dx_mm)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0)]
    big_box = _make_box_solid(1.0, 1.0, 0.0, 11.0, 11.0, 6.0, name="heatsink_big")
    spec = Solid3DThermalSpec(solids=(big_box,), refdes="HS", power_w=1.0, target_voxel_mm=0.1)

    res = solve_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm,
        solid_3d_specs=(spec,), max_voxels_per_solid=150, max_total_voxels=150,
    )
    assert len(res.solid_3d_results) == 1
    assert 0 < res.solid_3d_results[0].voxel_count <= 150


def test_obj_bridge_and_transient_and_baseline_invariance() -> None:
    # Build an OBJ with a 20x20x1.6 mm PCB slab (z=-1.6..0) and a 4x4x2 mm package at (10, 10, 0..2)
    def _obj_box(x0, y0, z0, x1, y1, z1, v_off):
        vs = [
            f"v {x0} {y0} {z0}", f"v {x1} {y0} {z0}", f"v {x1} {y1} {z0}", f"v {x0} {y1} {z0}",
            f"v {x0} {y0} {z1}", f"v {x1} {y0} {z1}", f"v {x1} {y1} {z1}", f"v {x0} {y1} {z1}",
        ]
        fs = [
            (1, 3, 2), (1, 4, 3), (5, 6, 7), (5, 7, 8),
            (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
            (3, 4, 8), (3, 8, 7), (4, 1, 5), (4, 5, 8),
        ]
        return vs + [f"f {a + v_off} {b + v_off} {c + v_off}" for a, b, c in fs]

    obj_lines = _obj_box(0, 0, -1.6, 20, 20, 0.0, 0) + _obj_box(8, 8, 0.0, 12, 12, 2.0, 8)
    obj_bytes = "\n".join(obj_lines).encode("utf-8")

    board = BoardGeometry(
        name="obj_board",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=(
            StackupLayer(name="TopLayer", kind="copper", thickness_m=35e-6, index=0),
            StackupLayer(name="Core", kind="dielectric", thickness_m=1.53e-3, index=1),
            StackupLayer(name="BottomLayer", kind="copper", thickness_m=35e-6, index=2),
        ),
        components=(
            Component(refdes="U1", component_id="c1", layer="TopLayer", x_mm=10.0, y_mm=10.0),
        ),
        pads=(
            Pad(
                refdes="U1",
                pin="1",
                net="GND",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                width_mm=3.0,
                height_mm=3.0,
            ),
        ),
    )

    specs, mapped, board_surf, warnings = prepare_thermal_3d_solids(board, obj_source=obj_bytes)
    assert warnings == []
    assert board_surf is not None
    assert board_surf.top_z_mm == pytest.approx(0.0)
    assert "U1" in mapped
    assert len(specs) == 1
    spec_u1 = Solid3DThermalSpec(
        solids=specs[0].solids, refdes="U1", power_w=1.0, target_voxel_mm=1.0
    )

    dx_mm = 2.0
    xs = np.arange(1.0, 20.0, dx_mm)
    ys = np.arange(1.0, 20.0, dx_mm)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=-1.6),
    ]
    trans = solve_transient_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm,
        duration_s=5.0, n_steps=5, solid_3d_specs=(spec_u1,), board_surface_3d=board_surf,
    )
    assert trans.total_heat_capacity_j_per_k > 0.0
    assert "U1" in trans.device_junction_temps_c
    # Temperature rises monotonically during constant power step
    u1_traj = trans.device_junction_temps_c["U1"]
    assert np.all(np.diff(u1_traj) > 0.0)

    # Baseline invariance: board without 3D solids produces identical outputs
    hs = HeatSourceSpec(name="U1", layer="TopLayer", region=(10.0, 10.0, 4.0, 4.0), power_w=1.0)
    base1 = solve_thermal_25d(
        layers=layers, x_coords_mm=xs, y_coords_mm=ys, dx_mm=dx_mm, dy_mm=dx_mm, heat_sources=(hs,)
    )
    base2 = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        heat_sources=(hs,),
        solid_3d_specs=(),
    )
    assert np.array_equal(base1.temperature_c, base2.temperature_c)
    assert base1.peak_temp_c == base2.peak_temp_c
    assert base1.solid_3d_results == []


def test_transient_step_voxel_network_nonuniform_device_waveforms_power_accounting() -> None:
    """Case B: STEP voxel_network with non-uniform per-device scales/waveforms conserves energy."""
    dx_mm = 2.0
    xs = np.arange(1.0, 20.0, dx_mm, dtype=np.float64)
    ys = np.arange(1.0, 20.0, dx_mm, dtype=np.float64)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=-1.6),
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=15.0,
        h_conv_bottom_w_per_m2k=15.0,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    box_u1 = _make_box_solid(2.0, 2.0, 0.0, 6.0, 6.0, 2.0, name="pkg_u1", refdes="U1", solid_id=0)
    box_u2 = _make_box_solid(
        12.0, 12.0, 0.0, 16.0, 16.0, 2.0, name="pkg_u2", refdes="U2", solid_id=1
    )
    spec_u1 = Solid3DThermalSpec(solids=(box_u1,), refdes="U1", power_w=1.0, target_voxel_mm=2.0)
    spec_u2 = Solid3DThermalSpec(solids=(box_u2,), refdes="U2", power_w=2.0, target_voxel_mm=2.0)

    tr = solve_transient_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        duration_s=1.0,
        n_steps=4,
        time_grid_mode="uniform",
        materials=mats,
        solid_3d_specs=(spec_u1, spec_u2),
        power_scale=1.0,
        device_power_scale={"U1": 0.5, "U2": 2.0},
        device_waveforms={"U1": {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.5}},
        record_snapshots=True,
    )

    assert len(tr.snapshots) == 4
    # t=0: U1 pulse active (1.0 * 0.5 = 0.5 W), U2 constant (2.0 * 2.0 = 4.0 W)
    assert tr.device_powers_w["U1"][0] == pytest.approx(0.5, rel=1e-9)
    assert tr.device_powers_w["U2"][0] == pytest.approx(4.0, rel=1e-9)
    assert tr.total_power_w[0] == pytest.approx(4.5, rel=1e-9)

    for k, snap in enumerate(tr.snapshots, start=1):
        t_k = float(tr.times_s[k])
        expected_u1_w = 0.5 if t_k <= 0.5 + 1e-12 else 0.0
        expected_u2_w = 4.0
        expected_total_w = expected_u1_w + expected_u2_w

        assert tr.device_powers_w["U1"][k] == pytest.approx(expected_u1_w, rel=1e-9)
        assert tr.device_powers_w["U2"][k] == pytest.approx(expected_u2_w, rel=1e-9)
        assert tr.total_power_w[k] == pytest.approx(expected_total_w, rel=1e-9)
        assert snap.total_power_w == pytest.approx(expected_total_w, rel=1e-9)

        by_ref = {d.refdes: d for d in snap.device_results}
        assert by_ref["U1"].power_w == pytest.approx(expected_u1_w, rel=1e-9)
        assert by_ref["U2"].power_w == pytest.approx(expected_u2_w, rel=1e-9)
        if expected_u1_w == 0.0:
            assert by_ref["U1"].heat_to_board_ratio == 0.0

        tol_k = max(1.0e-7, 1.0e-4 * float(tr.total_power_w[k]))
        assert tr.heat_balance_error_w[k] <= tol_k, (
            f"Step {k} (t={t_k}s): err={tr.heat_balance_error_w[k]} > tol={tol_k}"
        )


# ---------------------------------------------------------------------------
# 8. Vacuum zero-power radiation equilibrium & ambient sink parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("t_rad_c", [80.0, -40.0, 25.0])
def test_vacuum_zero_power_step_voxel_radiation_equilibrium(t_rad_c: float) -> None:
    """Zero-power STEP 3D voxel solid + PCB in vacuum must equilibrate to T_rad."""
    dx_mm = 2.0
    xs = np.arange(1.0, 12.0, dx_mm)
    ys = np.arange(1.0, 12.0, dx_mm)
    t_amb_c = 25.0

    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=-1.6),
    ]
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=t_rad_c,
    )
    housing = _make_box_solid(3.0, 3.0, 0.0, 9.0, 9.0, 3.0, name="plastic_housing", solid_id=0)
    spec = Solid3DThermalSpec(
        solids=(housing,),
        refdes="U_RAD",
        power_w=0.0,
        material_overrides={
            "plastic_housing": SolidMaterialProps(
                "plastic_housing",
                k_w_per_mk=0.25,
                rho_cp_j_per_m3k=1.5e6,
                emissivity=0.85,
            ),
        },
        target_voxel_mm=1.0,
        adiabatic_exterior=False,
    )

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=t_amb_c,
        materials=mats,
        solid_3d_specs=(spec,),
        rad_tol_c=1e-6,
    )

    assert res.boundary_converged
    assert abs(res.peak_temp_c - t_rad_c) < 1e-3
    assert abs(res.mean_temp_c - t_rad_c) < 1e-3
    assert len(res.solid_3d_results) == 1
    s3d = res.solid_3d_results[0]
    assert abs(s3d.peak_temp_c - t_rad_c) < 1e-3
    assert abs(s3d.mean_temp_c - t_rad_c) < 1e-3
    assert res.heat_balance_error_w < 1e-9


def test_step_voxel_ambient_radiation_sink_parity() -> None:
    """Explicit T_rad == T_amb (d_rad == 0) matches default radiation_sink_temp_c=None."""
    dx_mm = 2.0
    xs = np.arange(1.0, 12.0, dx_mm)
    ys = np.arange(1.0, 12.0, dx_mm)
    t_amb_c = 25.0

    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=1.0, z_mm=-1.6),
    ]
    body = _make_box_solid(3.0, 3.0, 0.0, 9.0, 9.0, 3.0, name="epoxy_body", solid_id=0)
    spec = Solid3DThermalSpec(
        solids=(body,),
        refdes="U_AMB",
        power_w=1.0,
        material_overrides={
            "epoxy_body": SolidMaterialProps(
                "epoxy_body",
                k_w_per_mk=0.8,
                rho_cp_j_per_m3k=1.8e6,
                emissivity=0.85,
            ),
        },
        target_voxel_mm=1.0,
        adiabatic_exterior=False,
    )

    mats_default = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="horizontal",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=None,
    )
    mats_explicit = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="horizontal",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=t_amb_c,
    )
    res_default = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=t_amb_c,
        materials=mats_default,
        solid_3d_specs=(spec,),
        rad_tol_c=1e-6,
    )
    res_explicit = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        ambient_temp_c=t_amb_c,
        materials=mats_explicit,
        solid_3d_specs=(spec,),
        rad_tol_c=1e-6,
    )

    assert res_default.boundary_converged and res_explicit.boundary_converged
    assert res_explicit.peak_temp_c == pytest.approx(res_default.peak_temp_c, abs=1e-9)
    assert res_explicit.solid_3d_results[0].peak_temp_c == pytest.approx(
        res_default.solid_3d_results[0].peak_temp_c, abs=1e-9
    )
    assert res_explicit.solid_3d_results[0].mean_temp_c == pytest.approx(
        res_default.solid_3d_results[0].mean_temp_c, abs=1e-9
    )
    assert res_explicit.heat_balance_error_w < 1e-6


# ---------------------------------------------------------------------------
# 6. Planar polygon ear-clipping correctness, STEP manifold & performance
# ---------------------------------------------------------------------------


def _polygon_area_3d(pts_3d: np.ndarray, normal: np.ndarray) -> float:
    """Compute unsigned area of a planar 3D polygon via Newell's method."""
    n_hat = normal / np.linalg.norm(normal)
    nxt = np.roll(pts_3d, -1, axis=0)
    return abs(0.5 * float(np.dot(np.cross(pts_3d, nxt).sum(axis=0), n_hat)))


def _make_convex_polygon_3d(n: int) -> np.ndarray:
    angles = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    return np.column_stack((15.0 * np.cos(angles), 15.0 * np.sin(angles), np.zeros(n)))


def _make_concave_filleted_polygon_3d(n: int) -> np.ndarray:
    angles = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    radii = np.full(n, 20.0)
    for center in (n // 8, 3 * n // 8, 5 * n // 8, 7 * n // 8):
        radii[center % n] = 13.0
    return np.column_stack((radii * np.cos(angles), radii * np.sin(angles), np.zeros(n)))


def _make_thin_c_bracket_polygon_3d(n: int) -> np.ndarray:
    half = n // 2
    theta_out = np.linspace(-5.0 * math.pi / 6.0, 5.0 * math.pi / 6.0, half)
    theta_in = np.linspace(5.0 * math.pi / 6.0, -5.0 * math.pi / 6.0, n - half)
    r_out = 20.0
    r_in = 19.2
    xs = np.concatenate([r_out * np.cos(theta_out), r_in * np.cos(theta_in)])
    ys = np.concatenate([r_out * np.sin(theta_out), r_in * np.sin(theta_in)])
    return np.column_stack((xs, ys, np.zeros(n)))


def _make_concave_flange_polygon_3d(n: int) -> np.ndarray:
    angles = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    radii = np.where(np.arange(n) % 2 == 0, 20.0, 16.0)
    return np.column_stack((radii * np.cos(angles), radii * np.sin(angles), np.zeros(n)))


def _make_collinear_edge_polygon_3d() -> np.ndarray:
    # L-shaped concave polygon with multiple collinear points along edges
    pts = [
        (0.0, 0.0, 0.0),
        (5.0, 0.0, 0.0),
        (10.0, 0.0, 0.0),
        (15.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
        (20.0, 4.0, 0.0),
        (20.0, 8.0, 0.0),
        (14.0, 8.0, 0.0),
        (8.0, 8.0, 0.0),
        (8.0, 14.0, 0.0),
        (8.0, 20.0, 0.0),
        (4.0, 20.0, 0.0),
        (0.0, 20.0, 0.0),
        (0.0, 10.0, 0.0),
    ]
    return np.asarray(pts, dtype=np.float64)


def _assert_valid_triangulation(
    pts_3d: np.ndarray,
    expected_normal: np.ndarray,
    tris: list[tuple[int, int, int]],
    *,
    allow_zero_area_tris: bool = False,
) -> None:
    n = pts_3d.shape[0]
    assert len(tris) == n - 2
    n_hat = expected_normal / np.linalg.norm(expected_normal)
    signed_area_sum = 0.0
    for i0, i1, i2 in tris:
        assert 0 <= i0 < n and 0 <= i1 < n and 0 <= i2 < n
        assert len({i0, i1, i2}) == 3
        cross = np.cross(pts_3d[i1] - pts_3d[i0], pts_3d[i2] - pts_3d[i0])
        signed_area = 0.5 * float(np.dot(cross, n_hat))
        if allow_zero_area_tris:
            assert signed_area >= -1e-12
        else:
            assert signed_area > 0.0
        signed_area_sum += signed_area
    expected_area = _polygon_area_3d(pts_3d, expected_normal)
    assert math.isclose(signed_area_sum, expected_area, rel_tol=1e-6, abs_tol=1e-9)


def _build_step_extruded_prism(pts_2d: np.ndarray, height: float, solid_name: str = "concave_prism") -> bytes:
    """Build an ISO 10303-21 MANIFOLD_SOLID_BREP prism from a CCW 2D polygon."""
    n = pts_2d.shape[0]
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('Concave prism STEP test'),'2;1');",
        "FILE_NAME('prism.step','2026-01-01T00:00:00',(''),(''),'','','');",
        "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF'));",
        "ENDSEC;",
        "DATA;",
    ]
    cur = 1

    def _add(body: str) -> int:
        nonlocal cur
        eid = cur
        cur += 1
        lines.append(f"#{eid} = {body};")
        return eid

    bot_ids = [_add(f"CARTESIAN_POINT('',({float(x)},{float(y)},0.0))") for x, y in pts_2d]
    top_ids = [_add(f"CARTESIAN_POINT('',({float(x)},{float(y)},{height}))") for x, y in pts_2d]

    face_ids: list[int] = []

    def _add_face(loop_pt_ids: list[int], normal: tuple[float, float, float]) -> None:
        loop_refs = ",".join(f"#{pid}" for pid in loop_pt_ids)
        pl_id = _add(f"POLY_LOOP('',({loop_refs}))")
        fb_id = _add(f"FACE_OUTER_BOUND('',#{pl_id},.T.)")
        n_dir = _add(f"DIRECTION('',({normal[0]},{normal[1]},{normal[2]}))")
        ax_id = _add(f"AXIS2_PLACEMENT_3D('',#{loop_pt_ids[0]},#{n_dir},$)")
        plane_id = _add(f"PLANE('',#{ax_id})")
        face_ids.append(_add(f"ADVANCED_FACE('',(#{fb_id}),#{plane_id},.T.)"))

    # Bottom face (-z, reversed loop for outward normal) and top face (+z)
    _add_face(list(reversed(bot_ids)), (0.0, 0.0, -1.0))
    _add_face(list(top_ids), (0.0, 0.0, 1.0))

    # Side quad faces
    for k in range(n):
        k_next = (k + 1) % n
        dx = float(pts_2d[k_next, 0] - pts_2d[k, 0])
        dy = float(pts_2d[k_next, 1] - pts_2d[k, 1])
        length = math.hypot(dx, dy)
        nx, ny = dy / length, -dx / length
        _add_face([bot_ids[k], bot_ids[k_next], top_ids[k_next], top_ids[k]], (nx, ny, 0.0))

    shell_id = _add(f"CLOSED_SHELL('',({','.join(f'#{fid}' for fid in face_ids)}))")
    _add(f"MANIFOLD_SOLID_BREP('{solid_name}',#{shell_id})")
    lines.extend(["ENDSEC;", "END-ISO-10303-21;"])
    return "\n".join(lines).encode("utf-8")


def test_triangulate_planar_polygon_shapes_winding_and_collinear() -> None:
    normal_pos = np.array([0.0, 0.0, 1.0])
    normal_neg = np.array([0.0, 0.0, -1.0])

    # 1. Convex polygon
    convex_pts = _make_convex_polygon_3d(64)
    _assert_valid_triangulation(convex_pts, normal_pos, _triangulate_planar_polygon(convex_pts, normal_pos))

    # 2. Concave filleted/notched polygon
    filleted_pts = _make_concave_filleted_polygon_3d(64)
    _assert_valid_triangulation(filleted_pts, normal_pos, _triangulate_planar_polygon(filleted_pts, normal_pos))

    # 3. Thin-walled C-bracket
    c_bracket_pts = _make_thin_c_bracket_polygon_3d(60)
    _assert_valid_triangulation(c_bracket_pts, normal_pos, _triangulate_planar_polygon(c_bracket_pts, normal_pos))

    # 4. Reversed winding (CW vertices with +Z normal, and CCW vertices with -Z normal)
    reversed_pts = c_bracket_pts[::-1].copy()
    _assert_valid_triangulation(reversed_pts, normal_pos, _triangulate_planar_polygon(reversed_pts, normal_pos))
    _assert_valid_triangulation(c_bracket_pts, normal_neg, _triangulate_planar_polygon(c_bracket_pts, normal_neg))

    # 5. Collinear-edge concave polygon
    collinear_pts = _make_collinear_edge_polygon_3d()
    _assert_valid_triangulation(
        collinear_pts,
        normal_pos,
        _triangulate_planar_polygon(collinear_pts, normal_pos),
        allow_zero_area_tris=True,
    )

    # 6. Degenerate all-collinear fallback terminates cleanly with n - 2 triangles
    degen_pts = np.array([[float(i), 0.0, 0.0] for i in range(6)], dtype=np.float64)
    degen_tris = _triangulate_planar_polygon(degen_pts, normal_pos)
    assert len(degen_tris) == 4


def test_step_loader_concave_c_bracket_prism_is_manifold() -> None:
    pts_3d = _make_thin_c_bracket_polygon_3d(40)
    height = 3.5
    raw = _build_step_extruded_prism(pts_3d[:, :2], height=height, solid_name="c_bracket_al")
    res = load_step_solids(raw, prefer_ocp=False)
    assert res.warnings == []
    assert len(res.solids) == 1
    solid = res.solids[0]
    assert solid.is_manifold
    expected_vol = _polygon_area_3d(pts_3d, np.array([0.0, 0.0, 1.0])) * height
    assert math.isclose(solid.volume_mm3, expected_vol, rel_tol=1e-5)


def test_triangulate_planar_polygon_performance_regression() -> None:
    normal = np.array([0.0, 0.0, 1.0])

    c_bracket_200 = _make_thin_c_bracket_polygon_3d(200)
    t0 = time.perf_counter()
    tris_c = _triangulate_planar_polygon(c_bracket_200, normal)
    dt_c = time.perf_counter() - t0
    _assert_valid_triangulation(c_bracket_200, normal, tris_c)
    assert dt_c < 0.25, f"200-vertex C-bracket triangulation took {dt_c * 1000:.1f} ms"

    flange_1000 = _make_concave_flange_polygon_3d(1000)
    t1 = time.perf_counter()
    tris_f = _triangulate_planar_polygon(flange_1000, normal)
    dt_f = time.perf_counter() - t1
    _assert_valid_triangulation(flange_1000, normal, tris_f)
    assert dt_f < 0.25, f"1000-vertex concave flange triangulation took {dt_f * 1000:.1f} ms"


def test_tim_interface_spec_matches_canonical_thermal_interface_spec() -> None:
    """ThermalInterfaceSpec(t_tim_m=0.2e-3) and TimInterfaceSpec(thickness_mm=0.2) agree exactly."""
    from eprjphys.solvers.thermal_3d_voxel import (
        ThermalInterfaceSpec,
        ThermalSolid3DSpec,
        coerce_thermal_interface,
        interface_conductance_w_per_k,
    )

    canonical = ThermalInterfaceSpec(
        t_tim_m=0.2e-3,
        k_tim_w_per_mk=2.5,
        r_c1_m2k_per_w=1.5e-5,
        contact_resistance_k_per_w=0.4,
    )
    legacy = TimInterfaceSpec(
        thickness_mm=0.2,
        k_w_per_mk=2.5,
        contact_resistance_m2k_per_w=1.5e-5,
        contact_resistance_k_per_w=0.4,
    )
    adapted = coerce_thermal_interface(legacy)
    assert adapted == canonical

    area_m2 = 4.0e-6
    total_area_m2 = 1.0e-4
    g_canonical = interface_conductance_w_per_k(
        area_m2, canonical, total_contact_area_m2=total_area_m2
    )
    g_legacy = interface_conductance_w_per_k(
        area_m2, adapted, total_contact_area_m2=total_area_m2
    )
    assert g_legacy == pytest.approx(g_canonical, rel=1e-12)

    # Also verify end-to-end solved temperatures match on equivalent 3D boxes
    # sharing identical geometry, material, voxelization, and TIM properties.
    dx_mm = 2.0
    xs = np.arange(1.0, 20.0, dx_mm)
    ys = np.arange(1.0, 20.0, dx_mm)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=-1.6),
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=10.0, h_conv_bottom_w_per_m2k=10.0, include_radiation=False
    )
    mat_al = SolidMaterialProps(
        name="al_block", k_w_per_mk=205.0, rho_cp_j_per_m3k=2.43e6, emissivity=0.85
    )
    hs = HeatSourceSpec(name="U1", layer="TopLayer", region=(10.0, 10.0, 4.0, 4.0), power_w=2.0)

    # Parametric solid using canonical ThermalInterfaceSpec(t_tim_m=0.2e-3)
    tim_si = ThermalInterfaceSpec(t_tim_m=0.2e-3, k_tim_w_per_mk=2.5)
    param_spec = ThermalSolid3DSpec(
        name="HS_SI",
        box_mm=(6.0, 6.0, 0.0, 14.0, 14.0, 4.0),
        voxel_size_mm=2.0,
        k_w_per_mk=mat_al.k_w_per_mk,
        rho_cp_j_per_m3k=mat_al.rho_cp_j_per_m3k,
        emissivity=mat_al.emissivity,
        attach_layer="TopLayer",
        interface=tim_si,
    )
    res_si = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        materials=mats,
        heat_sources=(hs,),
        solids_3d=(param_spec,),
    )

    # CAD solid using legacy TimInterfaceSpec(thickness_mm=0.2)
    tim_mm = TimInterfaceSpec(thickness_mm=0.2, k_w_per_mk=2.5)
    box = _make_box_solid(6.0, 6.0, 0.0, 14.0, 14.0, 4.0, name="HS_MM")
    cad_spec = Solid3DThermalSpec(
        solids=(box,),
        refdes="HS_MM",
        power_w=0.0,
        tim=tim_mm,
        material_overrides={"HS_MM": mat_al},
        target_voxel_mm=2.0,
    )
    res_mm = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        materials=mats,
        heat_sources=(hs,),
        solid_3d_specs=(cad_spec,),
    )

    s_si = res_si.solid_results["HS_SI"]
    s_mm = res_mm.solid_3d_results[0]
    assert s_mm.peak_temp_c == pytest.approx(s_si.peak_temp_c, rel=1e-2)
    assert s_mm.mean_temp_c == pytest.approx(s_si.mean_temp_c, rel=1e-2)
    assert res_mm.peak_temp_c == pytest.approx(res_si.peak_temp_c, rel=1e-2)


def test_unified_pipeline_handles_parametric_and_cad_solids_together() -> None:
    """Simultaneous solids_3d and solid_3d_specs share one unified pipeline and satisfy energy balance."""
    from eprjphys.solvers.thermal_3d_voxel import (
        ThermalInterfaceSpec,
        ThermalSolid3DSpec,
    )

    dx_mm = 2.0
    xs = np.arange(1.0, 30.0, dx_mm)
    ys = np.arange(1.0, 20.0, dx_mm)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=-1.6),
    ]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=12.0, h_conv_bottom_w_per_m2k=12.0, include_radiation=True
    )

    hs_board = HeatSourceSpec(name="R1", layer="TopLayer", region=(7.0, 10.0, 4.0, 4.0), power_w=1.5)
    param_hs = ThermalSolid3DSpec(
        name="PARAM_HS",
        box_mm=(4.0, 7.0, 0.0, 10.0, 13.0, 4.0),
        voxel_size_mm=2.0,
        k_w_per_mk=205.0,
        rho_cp_j_per_m3k=2.43e6,
        attach_layer="TopLayer",
        interface=ThermalInterfaceSpec(t_tim_m=0.1e-3, k_tim_w_per_mk=3.0),
    )
    cad_pkg = Solid3DThermalSpec(
        solids=(_make_box_solid(18.0, 7.0, 0.0, 24.0, 13.0, 3.0, name="U2_pkg"),),
        refdes="U2",
        power_w=2.0,
        tim=TimInterfaceSpec(thickness_mm=0.1, k_w_per_mk=3.0),
        target_voxel_mm=1.5,
    )

    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        materials=mats,
        heat_sources=(hs_board,),
        solids_3d=(param_hs,),
        solid_3d_specs=(cad_pkg,),
    )

    assert "PARAM_HS" in res.solid_results
    assert "U2" in res.solid_results
    assert [r.refdes for r in res.solid_3d_results] == ["U2"]
    assert res.solid_results["U2"].peak_temp_c == pytest.approx(
        res.solid_3d_results[0].peak_temp_c, rel=1e-12
    )
    assert abs(res.heat_balance_error_w) < 1e-6


def test_compatibility_facade_reexports_and_material_validation() -> None:
    """thermal_3d_mesh_voxel is a thin re-export facade and SolidMaterialProps validates inputs."""
    from eprjphys.solvers import thermal_3d_mesh_voxel as facade
    from eprjphys.solvers import thermal_3d_voxel as canonical

    assert facade.SolidMaterialProps is canonical.SolidMaterialProps
    assert facade.SOLID_MATERIAL_PRESETS is canonical.SOLID_MATERIAL_PRESETS
    assert facade.Solid3DThermalSpec is canonical.Solid3DThermalSpec
    assert facade.Solid3DThermalResult is canonical.MeshSolid3DThermalResult
    assert facade.TimInterfaceSpec is canonical.TimInterfaceSpec
    assert facade.Assembled3DVoxelNetwork is canonical.Assembled3DVoxelNetwork
    assert facade.assemble_3d_voxel_network is canonical.assemble_3d_voxel_network
    assert facade.resolve_solid_material is canonical.resolve_solid_material

    with pytest.raises(ValueError, match="k_w_per_mk"):
        SolidMaterialProps(name="bad_k", k_w_per_mk=0.0)
    with pytest.raises(ValueError, match="rho_cp_j_per_m3k"):
        SolidMaterialProps(name="bad_rcp", rho_cp_j_per_m3k=-1.0)
    with pytest.raises(ValueError, match="emissivity"):
        SolidMaterialProps(name="bad_eps", emissivity=1.5)
