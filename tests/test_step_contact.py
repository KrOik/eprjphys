"""A genuine AP214 B-rep, physical LED1 pads, and a thermal network witness."""

import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import shapely

from eprjphys.adapters import load_board
from eprjphys.adapters.step_faces import (
    StepFoot,
    _classify_face_rings,
    read_step_contact_faces,
    read_step_feet,
)
from eprjphys.core.ir import BoardOutline, Component, CopperPolygon, Pad, StackupLayer
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_path
from eprjphys.services import step_contact as service
from eprjphys.services.step_contact import (
    Bond,
    ContactSelection,
    PadContactPatch,
    Placement,
    StepContactInterface,
    bond_from_material,
    step_contact,
    suggest_step_alignment_and_selection,
)
from eprjphys.solvers.thermal_25d import ThermalLayerSpec, ThermalMaterialProps, solve_thermal_25d

STEP = Path(__file__).parent / "fixtures" / "public" / "thermal_feet.step"
POSE = Placement(90, 43.91406, 7.3279, 0.1)
SELECTION = ContactSelection(
    "6b68147ac1f45f79cf12501e260c4ebdb65d90cf201f40ec1ede5973cd546ef2",
    "8.0.1.2",
    ((1, "2"), (2, "1"), (3, "1")),
)


@pytest.fixture(scope="module")
def board():
    return load_board(demo_board_path())


@pytest.fixture(scope="module")
def ocp():
    pytest.importorskip("OCP", minversion="8.0")


def study(b, **kw):
    return step_contact(
        b,
        STEP,
        **(
            dict(
                refdes="LED1",
                pins=("1", "2"),
                placement=POSE,
                selection=SELECTION,
                bonds=(Bond("solder", 100, 50),),
                specific_m2k_w=1e-6,
                power_w=0.12,
            )
            | kw
        ),
    )


def test_no_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "OCP", None)
    with pytest.raises(RuntimeError, match="optional OCP"):
        read_step_feet(STEP)


def test_actual_step(ocp):
    feet = read_step_feet(STEP)
    assert sorted(p.area for _, p in feet.faces) == pytest.approx([0.02, 0.24, 0.32])
    assert sum(len(p.interiors) for _, p in feet.faces) == 1
    assert feet.lowest_mm == pytest.approx(0)
    assert feet.face_solid_ids == (1, 2, 3)


def test_intersection_and_network(ocp, board):
    r, interface = study(board)
    x, y = np.arange(42, 46, 0.1), np.arange(6, 11, 0.1)
    src = interface.heat_source_for_grid(["Top Layer"], x, y, 0.1, 0.1)
    assert verify_structured_dict(r).surface == "cli"
    assert r["lifted_gaps_mm"] == pytest.approx([0.05])
    assert r["footprint_mm2"] == pytest.approx(0.56)
    areas = [0.40005 * 0.4, 0.6**2 - 0.2**2]
    assert [p["area_mm2"] for p in r["patches"]] == pytest.approx(areas)
    assert shapely.from_wkb(src.contact_wkb_hex).area == pytest.approx(sum(areas))
    assert not src.region.covers(shapely.Point(POSE.x_mm, POSE.y_mm))
    assert sum(p["isothermal_share_w"] for p in r["patches"]) == pytest.approx(0.12)
    expected = 1 / sum(a / 3 for a in areas)
    assert r["resistance_k_w"] == pytest.approx(expected)
    assert r["isothermal_drop_k"] == pytest.approx(0.12 * expected)
    model = solve_thermal_25d(
        [ThermalLayerSpec("Top Layer", 35e-6, 1.0)],
        x,
        y,
        0.1,
        0.1,
        heat_sources=[src],
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=10, h_conv_bottom_w_per_m2k=500, include_radiation=False
        ),
    )
    result = model.device_results[0]
    # The 2R node represents the interface hot side only.
    assert result.junction_temp_c - result.board_temp_c == pytest.approx(0.12 * expected)
    assert result.heat_to_board_w == pytest.approx(0.12)
    assert result.heat_to_top_w == pytest.approx(0)


def test_series_and_partial_coverage(ocp, board):
    r, _ = study(board, bonds=(Bond("solder", 50, 50), Bond("tim", 50, 5)))
    assert r["resistance_k_w"] == pytest.approx(12 / 0.48002)
    with pytest.raises(ValueError, match="Missing physical contact"):
        study(board, placement=replace(POSE, yaw_deg=0))
    r, _ = study(board, placement=replace(POSE, yaw_deg=0), allow_partial_pins=True)
    assert r["missed_pins"] == ["1"]
    assert r["effective_area_mm2"] == pytest.approx(0.32)


def test_duplicate_face_and_pad(ocp, board, monkeypatch):
    feet = read_step_feet(STEP)
    monkeypatch.setattr(
        service,
        "read_step_feet",
        lambda path: replace(feet, faces=feet.faces * 2, face_solid_ids=feet.face_solid_ids * 2),
    )
    pads = [
        replace(p, copper_polygons=p.copper_polygons * 2) if p.refdes == "LED1" else p
        for p in board.pads
    ]
    r, _ = study(replace(board, pads=pads))
    assert r["overlap_removed_mm2"] == pytest.approx(0.56)
    assert r["effective_area_mm2"] == pytest.approx(0.48002)


@pytest.mark.parametrize(
    "pose", [replace(POSE, z_mm=0.099), replace(POSE, z_mm=0.101), replace(POSE, x_mm=0)]
)
def test_no_contact(ocp, board, pose):
    with pytest.raises(ValueError):
        study(board, placement=pose)


@pytest.mark.parametrize(
    "kw",
    [
        dict(bonds=()),
        dict(bonds=(Bond("tim", 100, None),)),
        dict(bonds=(Bond("tim", 0, 5),)),
        dict(bonds=(Bond("unknown", 100, 5),)),
        dict(specific_m2k_w=-1),
        dict(specific_m2k_w=np.nan),
        dict(pins=("2", "2")),
        dict(placement=replace(POSE, yaw_deg=True)),
        dict(pins=("absent",)),
    ],
)
def test_invalid(board, kw):
    with pytest.raises(ValueError):
        study(board, **kw)


def test_bad_pad(board):
    for kw in (dict(is_placeholder=True), dict(copper_polygons=()), dict(drill_mm=0.1)):
        pads = [replace(p, **kw) if p.refdes == "LED1" else p for p in board.pads]
        with pytest.raises(ValueError):
            study(replace(board, pads=pads))


def test_step_units_and_malformed(ocp, tmp_path):
    path = tmp_path / "bad.step"
    path.write_bytes(STEP.read_bytes().replace(b".MILLI.,.METRE.", b"$,.METRE."))
    with pytest.raises(ValueError, match="millimetre"):
        read_step_feet(path)
    path.write_bytes(b"not a STEP model")
    with pytest.raises(ValueError):
        read_step_feet(path)


def test_curved_solid_rejected(ocp, tmp_path):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeCylinder(0.2, 0.1).Shape(), STEPControl_AsIs)
    path = tmp_path / "round.step"
    writer.Write(str(path))
    with pytest.raises(ValueError, match="Only planar|Only straight"):
        read_step_feet(path)


def test_two_selected_pins_cannot_claim_same_copper(board):
    pad = next(p for p in board.pads if p.refdes == "LED1" and p.pin == "1")
    pads = [replace(pad, pin="2") if p.refdes == "LED1" and p.pin == "2" else p for p in board.pads]
    with pytest.raises(ValueError, match="overlap"):
        study(replace(board, pads=pads))


def _geometry_case(board, tmp_path, kind="three"):
    """Independent OCCT solids; synthetic board pads use exact rational coordinates."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound

    from eprjphys.core.ir import BoardOutline, CopperPolygon

    def box(x, y, z, w, h, t):
        return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), w, h, t).Shape()

    def rect(x0, y0, x1, y1):
        return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))

    a = box(0, 0, 0, 0.5, 1, 0.2)
    b = box(1, 0, 0, 1, 1, 0.2)
    plastic = box(0.5, 0, 0, 0.5, 1, 0.5)
    shapes = [a, b, plastic]
    polygons = [(rect(0, 0, 1, 1), ()), (rect(1, 0, 2, 1), ())]
    board_outline = rect(0, 0, 2, 1)
    if kind == "duplicate":
        shapes.append(box(0.25, 0, 0, 0.25, 1, 0.1))
    if kind == "tilted":
        tr = gp_Trsf()
        tr.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), 0.1)
        shapes.append(BRepBuilderAPI_Transform(box(0, 0, 1, 1, 1, 0.2), tr, True).Shape())
    if kind == "notch":
        plate = box(0, 0, 0, 2, 2, 0.2)
        notch = BRepAlgoAPI_Cut(plate, box(1, 1, -0.1, 2, 2, 0.4)).Shape()
        shapes = [BRepAlgoAPI_Cut(notch, box(0.25, 0.25, -0.1, 0.5, 0.5, 0.4)).Shape()]
        polygons = [(rect(2, 1, 4, 2.5), (rect(3.5, 1.875, 3.75, 2.125),))]
        board_outline = rect(0, 0, 5, 5)
    path = tmp_path / f"{kind}.step"
    builder, obj = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(obj)
    for shape in shapes:
        builder.Add(obj, shape)
    writer = STEPControl_Writer()
    assert writer.Transfer(obj, STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    top = next(p for p in board.pads if p.refdes == "LED1" and p.pin == "1")
    pads = [
        replace(
            top,
            pin=str(i),
            copper_polygons=(CopperPolygon(top.net, top.layer, outer, holes),),
        )
        for i, (outer, holes) in enumerate(polygons, 1)
    ]
    synthetic = replace(board, pads=pads, vias=[], outline=BoardOutline(board_outline))
    return synthetic, path


_ZERO_XY = Placement(0, 0, 0, 0.1)


def _independent_case(b, path, pairs, *, placement=_ZERO_XY):
    import hashlib

    import OCP

    selection = ContactSelection(
        hashlib.sha256(path.read_bytes()).hexdigest(), OCP.__version__, pairs
    )
    return step_contact(
        b,
        path,
        refdes="LED1",
        pins=tuple(p.pin for p in b.pads),
        placement=placement,
        bonds=(Bond("solder", 100, 50),),
        specific_m2k_w=1e-6,
        power_w=0.12,
        selection=selection,
    )


def test_exact_solid_roles_are_required(ocp, board, tmp_path):
    b, path = _geometry_case(board, tmp_path)
    pairs = ((1, "1"), (2, "2"))  # third solid is the same-height plastic body
    r, interface = _independent_case(b, path, pairs)
    assert r["excluded_solid_ids"] == [3]
    assert r["effective_area_mm2"] == pytest.approx(1.5)
    assert r["resistance_k_w"] == pytest.approx(2)
    assert not interface.region.covers(shapely.Point(0.75, 0.5))
    with pytest.raises(ValueError, match="different selected pad"):
        _independent_case(b, path, ((1, "2"), (2, "1")))
    with pytest.raises(ValueError, match="Unknown solid"):
        _independent_case(b, path, ((4, "1"), (2, "2")))
    with pytest.raises(ValueError, match="assignment"):
        _independent_case(b, path, ((1, "1"),))
    for v in (None, replace(SELECTION, step_sha256="0" * 64), replace(SELECTION, ocp="other")):
        with pytest.raises(ValueError, match="reviewed solid-to-pin map"):
            study(board, selection=v)


def test_actual_duplicate_plane_union(ocp, board, tmp_path):
    b, path = _geometry_case(board, tmp_path, "duplicate")
    r, _ = _independent_case(b, path, ((1, "1"), (2, "2"), (4, "1")))
    assert r["effective_area_mm2"] == pytest.approx(1.5)
    assert r["overlap_removed_mm2"] == pytest.approx(0.25)
    assert [p["area_mm2"] for p in r["patches"]] == pytest.approx([0.5, 1.0])


def test_disjoint_holes_notch_and_rotation(ocp, board, tmp_path):
    b, path = _geometry_case(board, tmp_path, "notch")
    r, interface = _independent_case(b, path, ((1, "1"),), placement=Placement(90, 4, 1, 0.1))
    # 1.5*2 land minus clipped 0.5*1 notch, 0.5^2 foot hole, independent 0.25^2 pad hole.
    expected = 3 - 0.5 - 0.25 - 0.0625
    assert r["effective_area_mm2"] == pytest.approx(expected)
    assert r["resistance_k_w"] == pytest.approx(3 / expected)
    for x, y in ((3.5, 1.5), (2.5, 2.25), (3.6, 2.0)):
        assert not interface.region.covers(shapely.Point(x, y))
    assert interface.region.covers(shapely.Point(2.25, 1.25))


def test_tilt_not_silently_skipped(ocp, board, tmp_path):
    _, path = _geometry_case(board, tmp_path, "tilted")
    with pytest.raises(ValueError, match="Tilted"):
        read_step_feet(path)


def test_checked_grid_rejects_missing_support(ocp, board, tmp_path):
    b, path = _geometry_case(board, tmp_path)
    _, interface = _independent_case(b, path, ((1, "1"), (2, "2")))
    names, x, y = ["Top Layer"], [0.5, 1.5], [0.25, 0.75]
    grid = interface.heat_source_for_grid
    with pytest.raises(ValueError, match="complete STEP contact"):
        grid(names, [0.25, 0.75], y, 0.5, 0.5)
    with pytest.raises(ValueError, match="uniform grid"):
        grid(names, [0.5, 1.4], y, 1, 0.5)
    with pytest.raises(ValueError, match="top copper"):
        grid(["Bottom Layer"], x, y, 1, 0.5)
    for mask in ([[1, 0], [1, 1]], [[0.4, 1], [1, 1]]):
        with pytest.raises(ValueError, match="insufficient board area"):
            grid(names, x, y, 1, 0.5, board_area_fraction=mask)
    ok = grid(names, x, y, 1, 0.5, board_area_fraction=[[0.5, 1], [0.5, 1]])
    assert ok.region.area == pytest.approx(1.5)


def test_nonisothermal_signed_heat_follows_real_network(ocp, board, tmp_path):
    from eprjphys.solvers.thermal_25d import BoardHeatSinkSpec

    b, path = _geometry_case(board, tmp_path)
    r, interface = _independent_case(b, path, ((1, "1"), (2, "2")))
    layers = [ThermalLayerSpec("Top Layer", 35e-6, 1.0)]
    x, y = np.array([0.5, 1.5]), np.array([0.25, 0.75])
    src = interface.heat_source_for_grid(["Top Layer"], x, y, 1, 0.5)
    # Symmetry reduces the two y rows to three unknowns: hot interface, left board, right board.
    # The second heat source is external: 0.6 W injected only into the left land.
    aux = np.array([[[0.3, 0.0], [0.3, 0.0]]])
    d = 0.05  # W/K per board column to ambient, not a fitted board property.
    sinks = [
        BoardHeatSinkSpec(str(i), shapely.box(i, 0, i + 1, 1), d, "Top Layer") for i in range(2)
    ]
    result = solve_thermal_25d(
        layers,
        x,
        y,
        1,
        0.5,
        heat_sources=[src],
        joule_power_map_w=aux,
        board_sinks=sinks,
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=0.0, h_conv_bottom_w_per_m2k=0.0, include_radiation=False
        ),
    )
    a, bcond = 0.5 / 3, 1 / 3  # Exact areas mm2 divided by 3e-6 m2 K/W, in W/K.
    c = 385 * 35e-6 + 0.8 * 1.6e-3  # one square of copper in parallel with the FR4 sheet
    mat = [[a + bcond, -a, -bcond], [-a, a + c + d, -c], [-bcond, -c, bcond + c + d]]
    hot, left, right = 25 + np.linalg.solve(mat, [0.12, 0.6, 0.0])
    q = np.array([a * (hot - left), bcond * (hot - right)])
    actual_q = (result.power_map_w - aux).sum(axis=(0, 1))
    assert actual_q == pytest.approx(q, abs=1e-9)
    assert q[0] < 0 < q[1] and sum(actual_q) == pytest.approx(0.12, abs=1e-9)
    assert [p["isothermal_share_w"] for p in r["patches"]] == pytest.approx([0.04, 0.08])
    # The equal-temperature split is NOT the actual signed heat flow.
    assert result.temperature_c[0] == pytest.approx(np.array([[left, right], [left, right]]))
    node = result.device_results[0]
    assert node.refdes == "LED1:STEP contact hot side"
    assert node.junction_temp_c == pytest.approx(hot)
    assert node.heat_to_board_w == pytest.approx(0.12)
    assert result.board_sink_heat_w == pytest.approx(0.72)
    assert abs(result.heat_balance_error_w) < 1e-9


def test_line_touch_is_not_contact(ocp, board, tmp_path):
    b, path = _geometry_case(board, tmp_path)
    p = b.pads[0]
    # Left foot ends at x=.5; touching the edge of the selected land has zero area.
    copper = replace(p.copper_polygons[0], exterior_mm=((0.5, 0), (1, 0), (1, 1), (0.5, 1)))
    partial = replace(b, pads=[replace(p, copper_polygons=(copper,)), b.pads[1]])
    with pytest.raises(ValueError, match="Missing physical contact"):
        _independent_case(partial, path, ((1, "1"), (2, "2")))


def test_pad_copper_net_must_match(board):
    p = next(p for p in board.pads if p.refdes == "LED1" and p.pin == "1")
    wrong = replace(
        p, copper_polygons=tuple(replace(cp, net="another net") for cp in p.copper_polygons)
    )
    with pytest.raises(ValueError, match="Bad pad polygon"):
        study(replace(board, pads=[wrong if q is p else q for q in board.pads]))


# ---------------------------------------------------------------------------
# M5c Non-OCP Unit Tests (run in standard .venv without cadquery-ocp-novtk)
# ---------------------------------------------------------------------------


def test_ocp_not_installed_error_clarity(monkeypatch):
    monkeypatch.setitem(sys.modules, "OCP", None)
    with pytest.raises(RuntimeError, match=r"pip install cadquery-ocp-novtk"):
        read_step_feet(STEP)
    with pytest.raises(RuntimeError, match=r"pip install cadquery-ocp-novtk"):
        read_step_contact_faces(STEP, allow_curved_edges=True, deflection_mm=0.002)


def test_classify_face_rings_nonconvex_and_bay_feature():
    # C-shaped outer ring: area = (10*10) - (6*6) = 64
    c_outer = (
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 2.0),
        (4.0, 2.0),
        (4.0, 8.0),
        (10.0, 8.0),
        (10.0, 10.0),
        (0.0, 10.0),
    )
    # Small hole inside the left spine of the C: area = 1*2 = 2
    spine_hole = ((1.0, 4.0), (2.0, 4.0), (2.0, 6.0), (1.0, 6.0))
    # Small disjoint feature inside the concave bay of the C (inside C's bbox, not covered): area 4
    bay_feature = ((6.0, 4.0), (8.0, 4.0), (8.0, 6.0), (6.0, 6.0))
    # Tiny island inside spine_hole? No, let's test an island inside a larger hole on bay_feature
    bay_hole = ((6.5, 4.5), (7.5, 4.5), (7.5, 5.5), (6.5, 5.5))

    polys = _classify_face_rings([bay_hole, spine_hole, c_outer, bay_feature])
    assert len(polys) == 2
    areas = sorted(p.area for p in polys)
    assert areas == pytest.approx([3.0, 62.0])
    c_poly = max(polys, key=lambda p: p.area)
    b_poly = min(polys, key=lambda p: p.area)
    assert len(c_poly.interiors) == 1
    assert len(b_poly.interiors) == 1


def _synthetic_alignment_board(
    *,
    layer: str = "Top Layer",
    x_mm: float = 10.0,
    y_mm: float = 20.0,
    angle_deg: float = 90.0,
):
    from eprjphys.core.ir import BoardGeometry

    stackup = [
        StackupLayer("Top Layer", 0, "copper", 35e-6),
        StackupLayer("Dielectric", 1, "dielectric", 1.5e-3, material="FR4"),
        StackupLayer("Bottom Layer", 2, "copper", 35e-6),
    ]
    outline = BoardOutline(((0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)))
    # Local pin 1 at (-1, -0.5) size 0.8x0.6; local pin 2 at (+1, +0.5) size 0.8x0.6
    # Asymmetric Y offset makes top vs bottom mirror (y -> -y) unambiguous!
    ang = np.radians(angle_deg)
    c, s = float(np.cos(ang)), float(np.sin(ang))
    dy_sign = -1.0 if layer == "Bottom Layer" else 1.0

    def place_pt(lx: float, ly: float) -> tuple[float, float]:
        ly_m = ly * dy_sign
        return (x_mm + lx * c - ly_m * s, y_mm + lx * s + ly_m * c)

    def pad_poly(cx: float, cy: float, w: float, h: float) -> tuple[tuple[float, float], ...]:
        hw, hh = w / 2.0, h / 2.0
        return tuple(
            place_pt(cx + dx, cy + dy)
            for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))
        )

    p1_center = place_pt(-1.0, -0.5)
    p2_center = place_pt(1.0, 0.5)
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="VCC",
            layer=layer,
            x_mm=p1_center[0],
            y_mm=p1_center[1],
            width_mm=0.8,
            height_mm=0.6,
            copper_polygons=(CopperPolygon("VCC", layer, pad_poly(-1.0, -0.5, 0.8, 0.6)),),
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="GND",
            layer=layer,
            x_mm=p2_center[0],
            y_mm=p2_center[1],
            width_mm=0.8,
            height_mm=0.6,
            copper_polygons=(CopperPolygon("GND", layer, pad_poly(1.0, 0.5, 0.8, 0.6)),),
        ),
    ]
    comp = Component(
        refdes="U1",
        component_id="cmp_u1",
        layer=layer,
        x_mm=x_mm,
        y_mm=y_mm,
        angle_deg=angle_deg,
    )
    return BoardGeometry(
        name="synthetic-align",
        stackup=stackup,
        outline=outline,
        pads=pads,
        components=[comp],
    )


def _synthetic_feet():
    # Solid 1: pin 1 metal foot at (-1, -0.5), area 0.8*0.6 = 0.48
    f1 = StepFoot(
        1, 0.0, shapely.box(-1.4, -0.8, -0.6, -0.2), exact_area_mm2=0.48, is_coplanar_lowest=True
    )
    # Solid 2: pin 2 metal foot at (+1, +0.5), area 0.8*0.6 = 0.48
    f2 = StepFoot(
        2, 0.0, shapely.box(0.6, 0.2, 1.4, 0.8), exact_area_mm2=0.48, is_coplanar_lowest=True
    )
    # Solid 3: large coplanar plastic mold body spanning across both pads (2.4 x 1.8 = 4.32 mm^2)
    f3 = StepFoot(
        3, 0.0, shapely.box(-1.2, -0.9, 1.2, 0.9), exact_area_mm2=4.32, is_coplanar_lowest=True
    )
    return (f1, f2, f3)


@pytest.mark.parametrize(
    ("layer", "angle_deg", "expected_mirror"),
    [
        ("Top Layer", 90.0, False),
        ("Bottom Layer", 30.0, True),
    ],
)
def test_suggest_step_alignment_top_and_bottom_mirror(layer, angle_deg, expected_mirror):
    b = _synthetic_alignment_board(layer=layer, x_mm=12.5, y_mm=18.0, angle_deg=angle_deg)
    feet = _synthetic_feet()
    suggestion = suggest_step_alignment_and_selection(
        b,
        "U1",
        feet,
        bond_thickness_mm=0.1,
        step_sha256="a" * 64,
        ocp="synthetic-1.0",
    )
    assert suggestion.is_bottom is expected_mirror
    assert suggestion.placement.mirror_y is expected_mirror
    assert suggestion.placement.yaw_deg == pytest.approx(angle_deg)
    assert suggestion.placement.x_mm == pytest.approx(12.5)
    assert suggestion.placement.y_mm == pytest.approx(18.0)
    assert suggestion.placement.z_mm == pytest.approx(0.1)
    assert suggestion.requires_confirmation is True
    # Only metal pin solids 1 and 2 are drafted; plastic mold body solid 3 is excluded!
    assert suggestion.draft_selection.solid_pins == ((1, "1"), (2, "2"))
    assert suggestion.excluded_solid_ids == (3,)
    assert suggestion.unmatched_pins == ()
    assert any("Solid 3" in w for w in suggestion.warnings)
    # Candidates are ranked with metal pins above the multi-pad mold body
    assert suggestion.candidates[0].solid_id in (1, 2)
    assert suggestion.candidates[0].confidence > 0.9
    mold_cands = [c for c in suggestion.candidates if c.solid_id == 3]
    assert mold_cands and all(c.confidence < 0.35 for c in mold_cands)


def test_bond_void_fraction_and_material_helpers(board, monkeypatch):
    # Validation checks on void_fraction
    for bad_void in (-0.01, 0.5, 0.75, float("nan"), True):
        with pytest.raises(ValueError, match="void_fraction"):
            Bond("solder", 100.0, 50.0, void_fraction=bad_void).effective_specific_m2k_w()

    b0 = Bond("solder", 100.0, 50.0, void_fraction=0.0)
    b20 = Bond("solder", 100.0, 50.0, void_fraction=0.2)
    assert b0.effective_specific_m2k_w() == pytest.approx(2.0e-6)
    assert b20.effective_specific_m2k_w() == pytest.approx(2.0e-6 / 0.8)

    # multiphysics_core.materials helper lookup
    mat_bond = Bond.from_material("sac305_solder", 55.0, void_fraction=0.1)
    assert mat_bond.material == "solder"
    assert mat_bond.k_w_mk == pytest.approx(55.0)
    assert mat_bond.effective_specific_m2k_w() == pytest.approx((55.0 * 1e-6) / (55.0 * 0.9))
    tim_bond = bond_from_material("tim_pad_standard", 250.0)
    assert tim_bond.material == "tim"
    with pytest.raises(ValueError, match="not a planar solder or TIM"):
        bond_from_material("conductive_via_fill", 100.0)

    # End-to-end step_contact scaling with mocked Feet (no OCP needed)
    from eprjphys.adapters.step_faces import Feet

    fake_feet = Feet(
        sha256="b" * 64,
        backend="mock-ocp",
        faces=((0.0, shapely.box(43.0, 7.0, 44.0, 8.0)),),
        lowest_mm=0.0,
        face_solid_ids=(1,),
        solid_count=1,
    )
    monkeypatch.setattr(service, "read_step_feet", lambda _p: fake_feet)
    p1 = next(p for p in board.pads if p.refdes == "LED1" and p.pin == "1")
    poly = shapely.Polygon(p1.copper_polygons[0].exterior_mm, p1.copper_polygons[0].holes_mm)
    cx, cy = poly.centroid.x, poly.centroid.y
    fake_feet = replace(
        fake_feet, faces=((0.0, shapely.box(cx - 0.1, cy - 0.1, cx + 0.1, cy + 0.1)),)
    )
    monkeypatch.setattr(service, "read_step_feet", lambda _p: fake_feet)

    sel = ContactSelection("b" * 64, "mock-ocp", ((1, "1"),))
    r0, _ = step_contact(
        board,
        STEP,
        refdes="LED1",
        pins=("1",),
        placement=Placement(0, 0, 0, 0.1),
        bonds=(Bond("solder", 100.0, 50.0, void_fraction=0.0),),
        specific_m2k_w=0.0,
        power_w=0.2,
        selection=sel,
    )
    r25, _ = step_contact(
        board,
        STEP,
        refdes="LED1",
        pins=("1",),
        placement=Placement(0, 0, 0, 0.1),
        bonds=(Bond("solder", 100.0, 50.0, void_fraction=0.25),),
        specific_m2k_w=0.0,
        power_w=0.2,
        selection=sel,
    )
    assert r25["total_specific_m2k_w"] == pytest.approx(r0["total_specific_m2k_w"] / 0.75)
    assert r25["resistance_k_w"] == pytest.approx(r0["resistance_k_w"] / 0.75)
    assert r25["provenance"]["model_basis"] == "analytical"
    assert r25["provenance"]["conservation"]["passed"] is True


def test_nonisothermal_two_pad_conductance_splitting_and_provenance():
    # Two pads: Pad 1 (0.5 mm^2) and Pad 2 (1.0 mm^2), total specific r'' = 3.0e-6 m^2*K/W
    # G1 = 0.5/3 W/K, G2 = 1.0/3 W/K, G_total = 0.5 W/K, R_total = 2.0 K/W
    r_spec = 3.0e-6
    p1_geom = shapely.box(0.0, 0.0, 0.5, 1.0)
    p2_geom = shapely.box(1.0, 0.0, 2.0, 1.0)
    g1 = 0.5e-6 / r_spec
    g2 = 1.0e-6 / r_spec
    patches = (
        PadContactPatch("1", p1_geom, 0.5, g1, 1.0 / g1, r_spec),
        PadContactPatch("2", p2_geom, 1.0, g2, 1.0 / g2, r_spec),
    )
    iface = StepContactInterface(
        refdes="U2",
        layer="Top Layer",
        region=shapely.union_all([p1_geom, p2_geom]),
        resistance_k_w=1.0 / (g1 + g2),
        power_w=0.12,
        pad_patches=patches,
        total_specific_m2k_w=r_spec,
    )

    # Case 1: Power-driven non-isothermal temperatures causing backflow from Pad 1
    # Analytical 2-branch star node: G1*(Tpkg - T1) + G2*(Tpkg - T2) = Q_total
    t1, t2, q_tot = 45.0, 30.0, 0.12
    expected_t_pkg = (q_tot + g1 * t1 + g2 * t2) / (g1 + g2)
    expected_q1 = g1 * (expected_t_pkg - t1)
    expected_q2 = g2 * (expected_t_pkg - t2)
    assert expected_q1 < 0.0 < expected_q2

    res = iface.effective_interface_conductances({"1": t1, "2": t2})
    assert res["total_conductance_w_k"] == pytest.approx(g1 + g2, abs=1e-12)
    assert res["total_resistance_k_w"] == pytest.approx(2.0, abs=1e-12)
    assert res["package_temp_c"] == pytest.approx(expected_t_pkg, abs=1e-12)
    assert res["per_pad"]["1"]["heat_w"] == pytest.approx(expected_q1, abs=1e-9)
    assert res["per_pad"]["2"]["heat_w"] == pytest.approx(expected_q2, abs=1e-9)
    assert (res["per_pad"]["1"]["heat_w"] + res["per_pad"]["2"]["heat_w"]) == pytest.approx(
        q_tot, abs=1e-9
    )
    assert res["energy_conservation_error_w"] < 1e-9

    prov = res["provenance"]
    assert prov["model_basis"] == "analytical"
    assert prov["confidence_level"] == "verified"
    assert prov["conservation"]["checked"] is True
    assert prov["conservation"]["passed"] is True
    assert prov["conservation"]["energy_rel_error"] < 1e-9

    # Case 2: Fixed T_pkg mode and grid-bound per-pad HeatSourceSpec output
    fixed = iface.effective_interface_conductances({"1": 35.0, "2": 25.0}, package_temp_c=40.0)
    assert fixed["per_pad"]["1"]["heat_w"] == pytest.approx(g1 * 5.0, abs=1e-9)
    assert fixed["per_pad"]["2"]["heat_w"] == pytest.approx(g2 * 15.0, abs=1e-9)
    assert fixed["total_power_w"] == pytest.approx(g1 * 5.0 + g2 * 15.0, abs=1e-9)

    x, y = np.array([0.5, 1.5]), np.array([0.25, 0.75])
    sources = iface.to_per_pad_heat_sources(
        ["Top Layer"], x, y, 1.0, 0.5, pad_temps_c={"1": 35.0, "2": 25.0}, package_temp_c=40.0
    )
    assert len(sources) == 2
    assert sum(s.power_w for s in sources) == pytest.approx(fixed["total_power_w"], abs=1e-9)
    assert sources[0].theta_jb_c_per_w == pytest.approx(1.0 / g1, abs=1e-9)
    assert sources[1].theta_jb_c_per_w == pytest.approx(1.0 / g2, abs=1e-9)

    # Verify positive per-pad sources integrate cleanly with solve_thermal_25d
    sim = solve_thermal_25d(
        [ThermalLayerSpec("Top Layer", 35e-6, 1.0)],
        x,
        y,
        1.0,
        0.5,
        heat_sources=list(sources),
        materials=ThermalMaterialProps(include_radiation=False),
    )
    assert abs(sim.heat_balance_error_w) < 1e-9


def test_curved_filleted_contact_faces(ocp, tmp_path):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    radius = 0.8
    writer = STEPControl_Writer()
    rc = writer.Transfer(BRepPrimAPI_MakeCylinder(radius, 0.3).Shape(), STEPControl_AsIs)
    assert rc == IFSelect_RetDone
    path = tmp_path / "cylinder_pad.step"
    assert writer.Write(str(path)) == IFSelect_RetDone

    with pytest.raises(ValueError, match="Only planar|Only straight"):
        read_step_feet(path)

    faces = read_step_contact_faces(path, allow_curved_edges=True, deflection_mm=0.002)
    assert len(faces.feet) == 1
    foot = faces.feet[0]
    expected_area = math.pi * radius**2
    assert foot.has_curved_edges is True
    assert foot.exact_area_mm2 == pytest.approx(expected_area, rel=1e-9)
    assert abs(foot.area_mm2 - expected_area) / expected_area < 1e-4
    assert faces.lowest_mm == pytest.approx(0.0, abs=1e-8)
