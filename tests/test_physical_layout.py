"""Geometry regressions use only independent synthetic circuits and footprints."""

from dataclasses import replace
from itertools import pairwise

import pytest
import shapely as sh

from eprjphys.adapters.kicad_pcb import _assemble_kicad_board, parse_sexpr
from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, TraceSegment, Via
from eprjphys.solvers.assembly_check import check_assembly
from eprjphys.solvers.copper_loops import check_loops
from eprjphys.solvers.stitch_coverage import pad_shape


def _board():
    return BoardGeometry(
        "coupon",
        stackup=[
            StackupLayer(s, i, "copper", 35e-6) for i, s in enumerate(("upper", "inner", "lower"))
        ],
    )


def _traces(points, width=0.4, net="link", layer="upper"):
    return [TraceSegment(net, layer, a, b, width) for a, b in pairwise(points)]


def _circle(layer="F", suffix="Fab"):
    return f'(fp_circle (center 0 0) (end 1 0) (layer "{layer}.{suffix}"))'


def _fp(ref, x, y=0, *, side="F", angle=0, fab=None, court=None, other=""):
    if fab is None:
        fab = f'(fp_rect (start -1 -1) (end 1 1) (layer "{side}.Fab"))'
    if court is None:
        court = f'(fp_rect (start -1.5 -1.5) (end 1.5 1.5) (layer "{side}.CrtYd"))'
    return f'''(footprint "sensor" (at {x} {y} {angle}) (layer "{side}.Cu")
        (property "Reference" "{ref}") {fab} {court} {other})'''


def _parse(*parts):
    root = parse_sexpr(
        '(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) ' + " ".join(parts) + ")"
    )[0]
    return root, _assemble_kicad_board(root, name="fixture")


def _assembly(*parts, **kw):
    return check_assembly(*_parse(*parts), **kw)[0]


@pytest.mark.parametrize("net", ["return", "GND", "signal_x", "9"])
def test_finite_width_crossings_and_tee(net):
    b = _board()
    b.traces = _traces([(-1, 0), (7, 0)], 1, net)
    b.traces += _traces([(0, -1), (0, 4), (6, 4), (6, -1)], 1, net)
    b.traces += _traces([(3, 4), (3, 6)], 0.25, net)
    result = check_loops(b)
    [row] = result["findings"]
    assert row["area_mm2"] == pytest.approx(15)
    assert row["face_mm2"] == pytest.approx(24)
    assert row["layer"] == "upper" and row["net"] == net
    assert row["status"] == "review" and len(row["objects"]) == 4
    assert row["junctions_mm"]
    b.traces.pop(2)
    assert check_loops(b)["status"] == "pass"


def test_thick_diagonal_without_coincident_endpoints():
    b = _board()
    b.traces = _traces([(0, 0), (0, 4), (4, 0), (0.55, 0)], 1)
    [row] = check_loops(b)["findings"]
    assert 0 < row["area_mm2"] < row["face_mm2"]
    b.traces[-1] = replace(b.traces[-1], end_mm=(1.2, 0))
    assert not check_loops(b)["findings"]


def test_pad_closes_two_paths_and_blind_via_does_not_bridge_layers():
    b = _board()
    b.traces = _traces([(0, -0.8), (4, 0), (0, 0.8)])
    b.pads = [Pad("P", "a", "link", "upper", 0, 0, 0.8, 2)]
    [r] = check_loops(b)["findings"]
    assert r["area_mm2"] > 0 and any(x["id"].startswith("pad:") for x in r["objects"])
    b.pads.clear()
    b.vias = [Via("link", 0, 0, 0.2, 2, "inner", "lower")]
    assert not check_loops(b)["findings"]
    b.vias[0] = replace(b.vias[0], start_layer="upper")
    assert check_loops(b)["findings"]
    b.traces[1] = replace(b.traces[1], layer="lower")
    assert not check_loops(b)["findings"]


def test_plane_thermal_drill_and_keep_clear_are_not_graph_edges():
    b = _board()
    b.polygons = [
        CopperPolygon(
            "link", "upper", ((0, 0), (8, 0), (8, 8), (0, 8)), (((2, 2), (6, 2), (6, 6), (2, 6)),)
        )
    ]
    b.pads = [Pad("K", "1", "link", "upper", 4, 4, 1, 1, 0.4)]
    for end in [(1, 4), (4, 1), (7, 4), (4, 7)]:
        b.traces += _traces([(4, 4), end])
    result = check_loops(b)
    assert result["status"] == "pass"
    assert sum(r["fill_windows"] for r in result["groups"]) == 1
    b.traces = _traces([(0.3, 0.3), (1.5, 0.3), (1.5, 1.5), (0.3, 1.5), (0.3, 0.3)])
    r = check_loops(b)
    assert not r["findings"] and sum(g["submerged"] for g in r["groups"]) == 1


def test_obstacles_and_intentional_ring_are_not_automatic_violations():
    b = _board()
    b.traces = _traces([(0, 0), (5, 0), (5, 6), (0, 6), (0, 0)])
    [r] = check_loops(b)["findings"]
    assert r["kind"] == "closed_ring" and r["status"] == "review"
    b.vias = [Via("unrelated", 2, 2, 0.3, 0.7, "upper", "inner")]
    b.pads = [Pad("H", "", "", "upper", 3, 3, 1, 1, 1, False)]
    [r] = check_loops(b)["findings"]
    assert r["kind"] == "obstacle_enclosed"
    assert any(o["net"] == "unrelated" for o in r["obstacles"])
    assert any(o["id"].startswith("drill") for o in r["obstacles"])


def test_zero_void_needs_a_real_closed_axis_path():
    b = _board()
    b.traces = _traces([(0, 0), (5, 0), (5, 0.4), (0, 0.4), (0, 0)], 1)
    [row] = check_loops(b)["findings"]
    assert row["kind"] == "merged_or_poured_cycle" and row["area_mm2"] == 0
    b.traces = b.traces[:2]
    b.pads = [Pad("Y", "2", "link", "upper", 5, 0, 0.5, 0.5)]
    assert check_loops(b)["status"] == "pass"


def test_round_corner_does_not_invent_copper_closure():
    # Diagonal x+y=1.9 (screen coordinates) clips the rectangular bound
    # but misses the radius-0.5 rounded corner of the 2 x 2 land.
    root, b = _parse(
        _fp(
            "T",
            0,
            other="""(pad "A" smd roundrect (at 0 0) (size 2 2)
        (roundrect_rratio 0.25) (layers "F.Cu") (net "9"))""",
        ),
        '(segment (start 0 0) (end 0 3) (width 0.1) (layer "F.Cu") (net "9"))',
        '(segment (start 0 1.9) (end 3 -1.1) (width 0.1) (layer "F.Cu") (net "9"))',
    )
    [row] = check_loops(b, root)["findings"]
    assert row["kind"] == "land_envelope_only" and row["area_mm2"] == 0
    assert row["envelope_area_mm2"] > 0 and row["open_gaps"][0]["distance_mm"] > 0
    assert b.pads[0].net == "9"
    b.pads[0] = replace(b.pads[0], copper_polygons=())
    [real] = check_loops(b, root)["findings"]
    assert real["area_mm2"] == pytest.approx(row["envelope_area_mm2"])


def test_back_side_pads_use_absolute_orientation_and_real_slot():
    root, b = _parse(
        _fp(
            "X",
            7,
            3,
            side="B",
            angle=90,
            other="""
        (pad "5" thru_hole oval (at 1 0 45) (size 3 1) (drill oval 1 0.6)
            (layers "*.Cu") (net "via"))""",
        )
    )
    [p] = b.pads
    assert (p.x_mm, p.y_mm) == pytest.approx((7, -2))
    assert pad_shape(p).area == pytest.approx(2 + 3.14159 / 4, abs=0.001)
    assert sh.Polygon(p.drill_outline_mm).area == pytest.approx(
        0.4 * 0.6 + 3.14159 * 0.09, abs=0.001
    )
    assert check_loops(b, root)["status"] == "pass"


def test_native_contours_ignore_ink_and_report_gap_or_touch():
    a = _fp("A", 0, fab='(fp_rect (start -1 -1) (end 1 1) (stroke (width 1)) (layer "F.Fab"))')
    b = _fp("Z", 2.5)
    [r] = _assembly(a, b)["findings"]
    assert r["kind"] == "courtyard" and r["area_mm2"] == pytest.approx(1.5)
    assert r["status"] == "blocked" and r["region"]["geometry_mm"]["type"] == "Polygon"
    rows = _assembly(a, b, fab_gap=0.6)["findings"]
    assert any(x["relation"] == "insufficient_clearance" and x["distance_mm"] == 0.5 for x in rows)
    result = _assembly(a, _fp("Z", 3))
    assert result["status"] == "review" and result["findings"][0]["relation"] == "touch"
    assert _assembly(a, _fp("Z", 3.5), courtyard_gap=0.5)["status"] == "pass"
    assert _assembly(a, _fp("Z", 0))["status"] == "blocked"


def test_rotation_mirror_through_hole_and_assembly_population():
    arm = '(fp_rect (start 0 1) (end 2 3) (layer "B.Fab"))'
    f = _fp("A", 10, 2, side="B", angle=90, fab=arm)
    result = _assembly(f, _fp("Y", 12, 1), _fp("N", 10, 2, side="B", other="(attr smd dnp)"))
    assert result["status"] == "pass" and result["skipped"][0]["ref"] == "N"
    fab = next(x for x in result["contours"] if x["ref"] == "A" and x["kind"] == "fab")
    assert fab["bounds_mm"] == pytest.approx([11, -2, 13, 0])
    pth = '(pad "6" thru_hole circle (at 0 0) (size 1 1) (drill 0.6) (layers "*.Cu"))'
    result = _assembly(f, _fp("H", 12, 1, other=pth))
    assert any(r["kind"] == "penetration" and r["face"] == "B" for r in result["findings"])
    result = _assembly(f, _fp("H", 12, 1, other=pth + _circle("B")))
    assert any(r["kind"] == "fab" and r["face"] == "B" for r in result["findings"])


def test_nonconvex_notch_arc_and_multiple_contours():
    polygon = """(fp_poly (pts (xy 0 0) (xy 6 0) (xy 6 1) (xy 1 1) (xy 1 6) (xy 0 6))
              (layer "F.Fab"))"""
    semicircle = """(fp_arc (start -1 0) (mid 0 1) (end 1 0) (layer "F.Fab"))
        (fp_line (start -1 0) (end 1 0) (layer "F.Fab"))"""
    a = _fp("A", 0, fab=polygon)
    b = _fp("B", 4, 4, fab=semicircle)
    result = _assembly(a, b)
    assert result["status"] == "pass"
    assert next(
        r["area_mm2"] for r in result["contours"] if r["kind"] == "fab" and r["ref"] == "B"
    ) == pytest.approx(3.14159 / 2, abs=0.001)
    result = _assembly(
        _fp("A", 0, fab=polygon + '(fp_rect (start 3 3) (end 5 5) (layer "F.Fab"))'), b
    )
    assert any(r["kind"] == "fab" for r in result["findings"])


@pytest.mark.parametrize(
    "broken",
    [
        '(fp_arc (start 0 0) (mid 0 0) (end 1 1) (layer "F.Fab"))',
        '(fp_poly (pts (xy 0 0) (xy 1 1) (xy 0 1) (xy 1 0)) (layer "F.Fab"))',
        '(fp_curve (layer "F.Fab"))',
    ],
)
def test_corrupt_primitives_remain_unchecked_without_fallback(broken):
    result = _assembly(
        _fp("M", 0, fab=broken, other='(pad "1" smd rect (at 2 2) (size 2 2) (layers "F.Cu"))')
    )
    assert result["status"] == "unchecked" and result["coverage"]["fab"]["checked"] == 0
    assert result["coverage"]["courtyard"]["fraction"] == 1
    assert "fallback" not in result["unknown"][0]


def test_padless_and_duplicate_footprints_remain_unchecked():
    empty = _assembly(_fp("M", 0, fab="", other=""))
    assert empty["status"] == "unchecked" and empty["coverage"]["fab"]["checked"] == 0
    assert "fallback" not in empty["unknown"][0]

    dup = _assembly(
        _fp("D", 0, fab="", other='(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))'),
        _fp("D", 5, fab="", other='(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))'),
    )
    assert dup["status"] == "unchecked"
    assert all("fallback" not in row for row in dup["unknown"])


@pytest.mark.parametrize(
    "legacy,expect_tag",
    [
        ("", "pads+F.CrtYd"),
        ('(fp_line (start 0 0) (end 1 1) (layer "F.Fab"))', "F.Fab_strokes"),
        (_circle() + '(fp_line (start 6 1) (end 7 1) (layer "F.Fab"))', "F.Fab_strokes"),
    ],
)
def test_legacy_missing_or_unclosed_fab_uses_conservative_fallback_without_inflating_coverage(
    legacy, expect_tag
):
    root, board = _parse(
        _fp("M", 0, fab=legacy, other='(pad "1" smd rect (at 2 2) (size 2 2) (layers "F.Cu"))')
    )
    placement = {}
    result, bodies = check_assembly(root, board, placement=placement)
    assert result["status"] == "review"
    assert result["coverage"]["fab"]["checked"] == 0
    assert result["coverage"]["fab"]["expected"] == 1
    assert result["coverage"]["courtyard"]["fraction"] == 1
    assert "M" not in bodies
    assert ("F", "fab") not in placement["M"]["shapes"]
    fb = result["unknown"][0]["fallback"]
    assert fb["status"] == "review" and expect_tag in fb["proxy_source"]


def test_fallback_four_classes_and_strict_collision_screening():
    pad = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))'
    silk = '(fp_rect (start -1.2 -1.2) (end 1.2 1.2) (layer "F.SilkS"))'

    # 1. Missing F.CrtYd (has F.Fab)
    no_crt = _assembly(_fp("C1", 0, court="", other=pad))
    assert no_crt["status"] == "review"
    assert no_crt["coverage"]["fab"]["checked"] == 1
    assert no_crt["coverage"]["courtyard"]["checked"] == 0
    assert no_crt["unknown"][0]["fallback"]["proxy_source"] == "pads+F.Fab"

    # 2. Missing F.Fab (has F.CrtYd), bare non-PnP pad with Paste
    bare = _assembly(
        _fp(
            "TP1",
            0,
            fab="",
            other=(
                '(attr exclude_from_pos_files) '
                '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste"))'
            ),
        )
    )
    assert bare["status"] == "review" and bare["coverage"]["fab"]["checked"] == 0
    assert bare["unknown"][0]["fallback"]["bare_non_pnp"] is True
    assert bare["unknown"][0]["fallback"]["proxy_source"] == "pads+F.CrtYd"

    # 3. Missing both F.Fab and F.CrtYd, only F.SilkS + pads
    both_missing = _assembly(_fp("L1", 0, fab="", court="", other=silk + pad))
    assert both_missing["status"] == "review"
    assert both_missing["coverage"]["fab"]["checked"] == 0
    assert both_missing["coverage"]["courtyard"]["checked"] == 0
    assert all(u["fallback"]["proxy_source"] == "pads+F.SilkS" for u in both_missing["unknown"])

    # 4a. True pad-to-Fab overlap -> blocked (fallback_fab)
    wide_pad = '(pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu"))'
    blocked_fab = _assembly(
        _fp("M1", 0, fab="", court="", other=wide_pad),
        _fp("U1", 1.5, 0),
    )
    assert blocked_fab["status"] == "blocked"
    assert any(
        f["kind"] == "fallback_fab" and f["status"] == "blocked" for f in blocked_fab["findings"]
    )
    assert all(u["fallback"]["status"] == "blocked" for u in blocked_fab["unknown"])

    # 4b. True pad-to-pad overlap between two fallback parts -> blocked (fallback_fab)
    blocked_pads = _assembly(
        _fp("M1", 0, fab="", court="", other=wide_pad),
        _fp("M2", 1.5, 0, fab="", court="", other=wide_pad),
    )
    assert blocked_pads["status"] == "blocked"
    assert any(
        f["kind"] == "fallback_fab" and f["status"] == "blocked" for f in blocked_pads["findings"]
    )

    # 4c. Proxy-hull overlap without pad overlap -> fallback_courtyard (review)
    hull_overlap = _assembly(
        _fp("M1", 0, fab="", court="", other=silk + pad),
        _fp("U1", 2.4, 0),
    )
    assert hull_overlap["status"] == "review"
    assert any(
        f["kind"] == "fallback_courtyard" and f["status"] == "review"
        for f in hull_overlap["findings"]
    )
    assert hull_overlap["unknown"][0]["fallback"]["nearest_ref"] == "U1"
    assert hull_overlap["unknown"][0]["fallback"]["nearest_gap_mm"] == 0.0

    # 4d. Unsupported custom pad cannot fall back -> stays unchecked
    bad_custom = _assembly(
        _fp(
            "K1",
            0,
            fab="",
            other='(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu"))',
        )
    )
    assert bad_custom["status"] == "unchecked"
    assert "fallback" not in bad_custom["unknown"][0]


def test_corrupt_or_unsupported_copper_cannot_be_reported_clean():
    root, b = _parse(_fp("T", 0, other='(pad "a" smd custom (at 1 1) (size 1 1) (layers "F.Cu"))'))
    assert check_loops(b, root)["status"] == "unchecked"
    with pytest.raises(ValueError):
        check_assembly(root, b, fab_gap=float("nan"))


def test_rotated_custom_land_and_unknown_primitive():
    from eprjphys.solvers.stitch_coverage import pad_shape

    pad = """(pad "a" smd custom (at 0 0 90) (size 1 1) (layers "F.Cu")
    (options (anchor rect)) (primitives
        (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1)) (width 0) (fill yes))))"""
    root, board = _parse(_fp("T", 0, other=pad))
    assert not check_loops(board, root)["unknown"]
    assert board.parse_warnings == []
    land = pad_shape(board.pads[0])
    assert land.area == pytest.approx(3.75)
    assert land.bounds[3] - land.bounds[1] == pytest.approx(3.5)
    for invalid in (pad.replace("gr_poly", "gr_curve"), pad.replace("width 0", "width 1")):
        root, board = _parse(_fp("T", 0, other=invalid))
        assert check_loops(board, root)["status"] == "unchecked"
        assert any("T.a" in w and "F.Cu" in w for w in board.parse_warnings)


@pytest.mark.parametrize(
    "prim_style",
    [
        "(stroke (width 0) (type solid)) (fill yes)",  # KiCad 7
        "(stroke (width 0) (type solid)) (fill solid)",  # KiCad 8/9
    ],
)
def test_kicad_7_8_9_custom_land_syntax_and_copper_mesh(prim_style):
    from eprjphys.solvers.mesh_25d import BoardDiscretization

    rotated_pad = f"""(pad "a" smd custom (at 0 0 90) (size 1 1) (layers "F.Cu")
        (options (anchor rect)) (primitives
            (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1)) {prim_style})))"""
    root, board = _parse(_fp("T", 0, other=rotated_pad))
    assert not check_loops(board, root)["unknown"]
    assert board.parse_warnings == []
    land = pad_shape(board.pads[0])
    assert land.area == pytest.approx(3.75)
    assert land.bounds[3] - land.bounds[1] == pytest.approx(3.5)

    # 10.5 mm^2 L-shaped custom pad on U1.1 overlapping U1.2 on net RF_OUT
    l_pad = f"""(pad "1" smd custom (at 0 0) (size 0.2 0.2) (layers "F.Cu") (net 1 "RF_OUT")
        (options (anchor rect)) (primitives
            (gr_poly
                (pts (xy -0.5 -0.5) (xy 4.5 -0.5) (xy 4.5 1.0) (xy 1.0 1.0) (xy 1.0 3.0) (xy -0.5 3.0))
                {prim_style})))
        (pad "2" smd rect (at 4.0 0.25) (size 0.5 0.5) (layers "F.Cu") (net 1 "RF_OUT"))"""
    root, board = _parse('(net 1 "RF_OUT")', _fp("U1", 10, 10, other=l_pad))
    assert not check_loops(board, root)["unknown"]
    assert board.parse_warnings == []
    pad1 = next(p for p in board.pads if p.pin == "1")
    assert len(pad1.copper_polygons) == 1
    assert pad_shape(pad1).area == pytest.approx(10.5)
    mesh = BoardDiscretization(board, dx_mm=0.25).copper("RF_OUT")
    assert mesh.n_comp == 1


@pytest.mark.parametrize(
    "bad_pad",
    [
        """(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_curve (pts (xy 0 0) (xy 1 0) (xy 1 1) (xy 0 1))
                    (stroke (width 0) (type solid)) (fill solid))))""",
        """(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_line (start 0 0) (end 2 0) (stroke (width 0) (type solid)))))""",
        """(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1))
                    (stroke (width 1) (type solid)) (fill solid))))""",
        """(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1))
                    (stroke (width 0) (type solid)) (fill none))))""",
        """(pad "1" thru_hole custom (at 0 0) (size 1 1) (drill 0.5) (layers "*.Cu")
            (options (anchor rect)) (primitives
                (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1))
                    (stroke (width 0) (type solid)) (fill solid))))""",
    ],
)
def test_custom_land_unsupported_primitives_emit_parse_warnings(bad_pad):
    root, board = _parse(_fp("U1", 0, other=bad_pad))
    assert check_loops(board, root)["status"] == "unchecked"
    assert board.pads[0].copper_polygons == ()
    assert len(board.parse_warnings) == 1
    warning = board.parse_warnings[0]
    assert "U1.1" in warning
    expected_layer = "Multi-Layer" if "thru_hole" in bad_pad else "F.Cu"
    assert expected_layer in warning


def test_mixed_valid_and_invalid_custom_pads_warn_only_for_invalid():
    pads = """
        (pad "1" smd custom (at 0 0) (size 0.5 0.5) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1))
                    (stroke (width 0) (type solid)) (fill solid))))
        (pad "2" smd custom (at 5 0) (size 0.5 0.5) (layers "F.Cu")
            (options (anchor rect)) (primitives
                (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1) (xy 0 1))
                    (stroke (width 0.5) (type solid)) (fill solid))))"""
    root, board = _parse(_fp("U1", 0, other=pads))
    pad1 = next(p for p in board.pads if p.pin == "1")
    pad2 = next(p for p in board.pads if p.pin == "2")
    assert len(pad1.copper_polygons) == 1
    assert pad2.copper_polygons == ()
    assert len(board.parse_warnings) == 1
    assert "U1.2" in board.parse_warnings[0]
    assert "F.Cu" in board.parse_warnings[0]
    assert "U1.1" not in board.parse_warnings[0]
    assert check_loops(board, root)["status"] == "unchecked"
