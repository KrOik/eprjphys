"""Route constraints exercised on anonymous artificial boards."""

from dataclasses import replace

import pytest
import shapely as sh

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.functional_space import corridors
from eprjphys.solvers.layout_audit import audit
from eprjphys.solvers.layout_choice import select
from eprjphys.solvers.layout_gate import _issues
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.route_grid import LocalGrid


def base():
    return BoardGeometry(
        "case",
        stackup=[
            StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("F.Cu", "In1.Cu", "B.Cu"))
        ],
        outline=BoardOutline(((-10, -10), (20, -10), (20, 15), (-10, 15))),
    )


def data():
    b = base()
    b.components = [Component(s, "receiver", "F.Cu", x, 0) for s, x in [("U55", 0), ("U78", 10)]]
    for i, n in enumerate(("LINK_P", "LINK_N")):
        b.pads.extend(
            Pad(s, str(i), n, "F.Cu", x, i, 0.4, 0.4) for s, x in [("U55", 0), ("U78", 10)]
        )
        b.traces.append(TraceSegment(n, "F.Cu", (0, i), (10, i), 0.2))
    return b


def test_only_physical_vias_on_trunk_count_and_limits_block():
    b = data()
    b.pads[2] = replace(b.pads[2], plated=True, drill_mm=0.2)
    b.traces[1] = replace(b.traces[1], layer="B.Cu", end_mm=(6, 1))
    b.traces.append(TraceSegment("LINK_N", "F.Cu", (6, 1), (10, 1), 0.2))
    b.vias = [
        Via("LINK_N", x, 1, 0.2, 0.44, "F.Cu", "B.Cu", is_tht_pad=(x == 0)) for x in (0, 3, 6)
    ]
    d = audit(b, routing={"balanced_vias": True, "max_vias": 0})
    row = d["route_quality"]["pairs"][0]
    assert row["via_counts"] == [0, 1]
    assert {"via_budget", "via_imbalance"} <= set(row["hard_issues"])
    assert any(k.startswith("route_limit/") and "via_imbalance" in k for k in d["findings"])
    assert any(m["candidates"] for m in d["repair_plan"]["pair_search"])
    assert b.traces[1].layer == "B.Cu"


def test_joint_search_width_and_obstacle_aware():
    b = data()
    b.traces.pop()
    points = [(0, 1), (1, 1), (3, 3), (7, 3), (9, 1), (10, 1)]
    b.traces.extend(
        TraceSegment("LINK_N", "F.Cu", x, y, 0.2) for x, y in zip(points, points[1:], strict=False)
    )
    d = audit(b, routing={"gap": 0.8, "max_skew": 0.1})
    plan = d["repair_plan"]["pair_search"][0]
    assert plan["tested"] and plan["candidates"]
    for c in plan["candidates"]:
        assert c["skew_mm"] <= 0.1 and c["via_counts"] == [0, 0]
        a, z = map(sh.LineString, c["paths_mm"])
        assert a.distance(z) >= 0.99999
    b.traces.append(TraceSegment("block", "F.Cu", (5, -10), (5, 15), 1))
    plan = audit(b, routing={"gap": 0.8, "max_skew": 0.1})["repair_plan"]["pair_search"][0]
    assert not plan["candidates"] and "block" in plan["conflicts"]


def switches():
    b = base()
    names = ["Q31", "Q57", "U41"]
    b.components = [
        Component(r, "device", "F.Cu", x, 0) for r, x in zip(names, [0, 10, 5], strict=True)
    ]
    b.pads = [
        Pad("Q31", "2", "floating", "F.Cu", 0, 0, 1, 1),
        Pad("Q57", "3", "floating", "F.Cu", 10, 0, 1, 1),
        Pad("U41", "4", "info", "F.Cu", 5, 0, 0.6, 0.6),
    ]
    pl = {
        c.refdes: dict(
            anchor=(x, 0), angle=0, locked=False, shapes={("F", "fab"): sh.box(x - 1, -1, x + 1, 1)}
        )
        for c, x in zip(b.components, [0, 10, 5], strict=True)
    }
    return b, pl


def test_corridor_uses_canonical_physical_faces_without_fabrication_contours():
    b, _ = switches()
    for name, face in (("Top Layer", "F"), ("Bottom Layer", "B")):
        b.pads = [replace(p, layer=name) for p in b.pads]
        rows = corridors(LayoutContext(b), {"returns": []}, {}, [("Q31", "Q57")])
        assert len(rows) == 1 and rows[0]["face"] == face
        assert rows[0]["status"] == "review"
        assert [item["ref"] for item in rows[0]["intrusions"]] == ["U41"]
    b.pads[0] = replace(b.pads[0], layer="Top Layer")
    (row,) = corridors(LayoutContext(b), {"returns": []}, {}, [("Q31", "Q57")])
    assert row["status"] == "unchecked" and row["reason"] == "no common component face"


def test_derived_corridor_and_lock():
    b, pl = switches()
    q = {
        "returns": [
            dict(switch="Q31", driver="U3", reference="floating", signals=["s1"]),
            dict(switch="Q57", driver="U7", reference="quiet", signals=["s2"]),
        ]
    }
    d = corridors(LayoutContext(b), q, pl, [])[0]
    assert d["status"] == "review" and d["intrusions"][0]["pins"] == ["4"]
    assert d["group_search"]["candidates"]
    pl["U41"]["locked"] = True
    assert not corridors(LayoutContext(b), q, pl, [])[0]["group_search"]["candidates"]


def test_corridor_is_explicit_only_when_bodies_are_known():
    b, pl = switches()
    options = dict(keep_clear=[["Q31", "Q57"]])
    d = audit(b, placement=pl, space_options=options)
    assert d["functional_space"]["corridors"][0]["status"] == "blocked"
    d.update(
        assembly={"unknown": [], "findings": []},
        copper_loops={"unknown": [], "findings": []},
        native_drc={"failure": "test"},
    )
    assert any(
        state == "blocked" and str(k).startswith("space_limit/") for _, state, k in _issues(d)
    )
    pl["Q31"]["shapes"].clear()
    assert (
        audit(b, placement=pl, space_options=options)["functional_space"]["corridors"][0]["status"]
        == "review"
    )
    b.pads[2] = replace(b.pads[2], layer="B.Cu")
    pl["U41"]["shapes"] = {("B", "fab"): sh.box(4, -1, 6, 1)}
    assert not audit(b, placement=pl, space_options=options)["functional_space"]["corridors"][0][
        "intrusions"
    ]


def test_automatic_shield_and_true_lands_not_surrogate_barrels():
    b = base()
    b.traces = [TraceSegment("SHLD", "F.Cu", (0, 0), (10, 0), 0.2)]
    b.pads = [Pad("JZ", "0", "SHLD", "F.Cu", 5, 0, 2, 0.4, drill_mm=0.2, plated=True)]
    b.vias = [Via("SHLD", 5, 0, 0.2, 2, "F.Cu", "B.Cu", is_tht_pad=True)]
    b.polygons = [CopperPolygon("plain", "F.Cu", ((0, 0.6), (12, 0.6), (12, 2), (0, 2)))]
    check = audit(b)["functional_space"]["isolation"][0]
    assert check["status"] == "review" and check["minimum_mm"] == pytest.approx(0.4)
    assert check["layers"][0]["by_type_mm"]["track/fill"] == pytest.approx(0.5)
    assert (
        audit(b, space_options={"isolation_mm": 0.6})["functional_space"]["isolation"][0]["status"]
        == "blocked"
    )
    pair = ["SHLD", "plain", 0.3]
    assert (
        audit(b, space_options={"isolate": [pair]})["functional_space"]["isolation"][0]["status"]
        == "pass"
    )
    with pytest.raises(ValueError):
        audit(b, space_options={"isolate": [pair, pair]})


@pytest.mark.parametrize(
    ("x", "status", "gap"), [(6, "unchecked", 5), (1.4, "blocked", 0.4), (0.5, "blocked", 0)]
)
def test_off_board_lands_do_not_certify_or_mask_board_clearance(x, status, gap):
    b = base()
    b.pads = [
        Pad("J1", "1", "A", "F.Cu", 0, 0, 1, 1),
        Pad("J2", "1", "B", "F.Cu", x, 0, 1, 1),
        Pad("C1", "1", "A", "F.Cu", 25, 0, 1, 1),
        Pad("C1", "2", "B", "F.Cu", 27, 0, 1, 1),
    ]
    result = audit(b, space_options={"isolate": [["A", "B", 0.8]]})
    row = result["functional_space"]["isolation"][0]
    assert row["status"] == status
    assert row["minimum_mm"] == pytest.approx(gap)
    assert row["coverage_issues"] == ["off_board_copper"]
    if status == "unchecked":
        assert "isolation/A/B" in result["functional_unknown"]
        assert row["unclipped_witness"]["gap_mm"] == 1
    else:
        assert "space_limit/isolation/A/B" in result["functional_findings"]


@pytest.mark.parametrize("cutout", [True, False])
def test_clearance_requires_measurable_copper_inside_board(cutout):
    b = base()
    hole = ((-1, -1), (4, -1), (4, 4), (-1, 4))
    b.outline = replace(b.outline, cutouts_mm=(hole,)) if cutout else None
    b.traces = [TraceSegment(net, "F.Cu", (0, y), (3, y), 0.2) for net, y in [("A", 0), ("B", 2)]]
    result = audit(b, space_options={"isolate": [["A", "B", 0.8]]})
    row = result["functional_space"]["isolation"][0]
    assert row["status"] == "unchecked"
    assert row["minimum_mm"] is None and not row["layers"]
    assert row["unclipped_witness"]["gap_mm"] == pytest.approx(1.8)
    assert ("off_board_copper" if cutout else "missing_board_outline") in row["coverage_issues"]


@pytest.mark.parametrize("source", ["fill", "via", "placeholder"])
def test_clearance_incomplete_even_with_a_valid_on_board_witness(source):
    b = base()
    b.traces = [TraceSegment(net, "F.Cu", (0, y), (3, y), 0.2) for net, y in [("A", 0), ("B", 2)]]
    if source == "fill":
        b.polygons = [CopperPolygon("A", "F.Cu", ((25, 0), (26, 0), (26, 1), (25, 1)))]
    elif source == "via":
        b.vias = [Via("A", 25, 0, 0.3, 0.6, "F.Cu", "B.Cu")]
    else:
        b.pads = [Pad("R1", "1", "A", "F.Cu", 0, 2, 1, 1, is_placeholder=True)]
    result = audit(b, space_options={"isolate": [["A", "B", 0.8]]})
    row = result["functional_space"]["isolation"][0]
    assert row["status"] == "unchecked"
    assert row["minimum_mm"] == pytest.approx(1.8)
    issue = "placeholder_pad" if source == "placeholder" else "off_board_copper"
    assert row["coverage_issues"] == [issue]


def test_disconnected_return_does_not_mask_missing_copper():
    b = data()
    b.traces.extend([TraceSegment("ref", "B.Cu", (0, y), (10, y), 0.25) for y in [0, 5]])
    b.pads.extend(
        Pad(r, "3", "ref", "B.Cu", x, 5, 0.35, 0.35) for r, x in [("U55", 0), ("U78", 10)]
    )
    d = audit(b, routing={"returns": [["LINK_P", "ref"]]})
    assert d["route_quality"]["returns"][0]["max_gap_mm"] > 4
    assert any(k.startswith("split_reference/") for k in d["unknown"])


def test_source_return_detour_gets_an_improving_proposal():
    b = base()
    b.components = [
        Component("Q17", "part", "F.Cu", 8, 0, pin_functions={"1": "G", "2": "S", "3": "D"}),
        Component("U77", "ic", "F.Cu", 0, 0, pin_functions={"1": "OUT", "2": "HS", "3": "HB"}),
    ]
    for ref, x, third in [("Q17", 8, "supply"), ("U77", 0, "cell")]:
        b.pads.extend(
            Pad(ref, str(i + 1), net, "F.Cu", x, i, 0.3, 0.3)
            for i, net in enumerate(("pulse", "ref", third))
        )
    b.traces = [TraceSegment("pulse", "F.Cu", (0, 0), (8, 0), 0.2)]
    path = [(0, 1), (1, 1), (1, 5), (7, 5), (7, 1), (8, 1)]
    b.traces.extend(
        TraceSegment("ref", "F.Cu", a, z, 0.2) for a, z in zip(path, path[1:], strict=False)
    )
    report = audit(b)
    row = report["repair_plan"]["return_search"][0]
    assert (
        row["candidates"][0]["predicted_gap_mm"]
        < report["route_quality"]["returns"][0]["max_gap_mm"]
    )


def test_grid_walks_around_wall_and_duplicate_is_not_a_tradeoff():
    grid = LocalGrid([(0, 0), (10, 0)], 0.2, 0.2)
    obs = (sh.STRtree([sh.box(3, -1, 6, 1)]), ["foreign"])
    route = grid.solve(grid.free(obs, "signal", 0.3, None))
    assert sh.LineString(route).distance(obs[0].geometries[0]) > 0.25
    d = audit(data())
    d["board_sha256"] = "same"
    assert select(d, [d])["status"] == "selected"


@pytest.mark.parametrize(
    "routing", [dict(max_vias=-1), dict(max_skew=0), dict(search_clearance=float("inf"))]
)
def test_bad_constraints(routing):
    with pytest.raises(ValueError):
        audit(data(), routing=routing)


@pytest.mark.parametrize("last_has_copper", [False, True])
def test_sensitive_geometry_preserves_metal_inputs(last_has_copper):
    from eprjphys.solvers.ampacity import screen_board

    b = data()
    if last_has_copper:
        b.traces.append(TraceSegment("LINK_N", "B.Cu", (0, 2), (10, 2), 0.3))
    metal = dict(copper_um=47.0, layer_um={"In1.Cu": 19.0}, plating_um=21.0)
    paths = [("U55.0", "U78.0", 0.17)]
    d = audit(b, sensitive=["LINK_N"], metal=metal, paths=paths)
    assert d["conditions"]["metal"] == metal
    assert d["ampacity"] == screen_board(b, paths=paths, **metal)
    assert d["ampacity"]["paths"][0]["thickness_source"] == "override"


def _isolated_domain_board(*, include_shield=False):
    b = base()
    b.components = [
        Component(
            "U1",
            "iso",
            "F.Cu",
            5,
            0,
            value="ISO_DCDC",
            pin_functions={"1": "VIN", "2": "GND_IN", "3": "VOUT", "4": "GND_OUT"},
        ),
        Component("C1", "cap_p", "F.Cu", 1, 0, value="1u"),
        Component("C2", "cap_s", "F.Cu", 9, 0, value="1u"),
    ]
    # Primary pins are only 0.6 mm apart; barrier gap to secondary is > 5 mm.
    b.pads = [
        Pad("U1", "1", "PRI_V", "F.Cu", 2.0, 0.0, 0.4, 0.4),
        Pad("U1", "2", "EARTH", "F.Cu", 2.0, 1.0, 0.4, 0.4),
        Pad("C1", "1", "PRI_V", "F.Cu", 0.5, 0.0, 0.4, 0.4),
        Pad("C1", "2", "EARTH", "F.Cu", 0.5, 1.0, 0.4, 0.4),
        Pad("U1", "3", "SEC_V", "F.Cu", 8.0, 0.0, 0.4, 0.4),
        Pad("U1", "4", "GND", "F.Cu", 8.0, 1.0, 0.4, 0.4),
        Pad("C2", "1", "SEC_V", "F.Cu", 9.5, 0.0, 0.4, 0.4),
        Pad("C2", "2", "GND", "F.Cu", 9.5, 1.0, 0.4, 0.4),
    ]
    b.traces = [
        TraceSegment("PRI_V", "F.Cu", (0.5, 0.0), (2.0, 0.0), 0.2),
        TraceSegment("EARTH", "F.Cu", (0.5, 1.0), (2.0, 1.0), 0.2),
        TraceSegment("SEC_V", "F.Cu", (8.0, 0.0), (9.5, 0.0), 0.2),
        TraceSegment("GND", "F.Cu", (8.0, 1.0), (9.5, 1.0), 0.2),
    ]
    # Unattached isolated secondary copper island (e.g. sub-regulator rail with no fitted pads).
    b.polygons = [
        CopperPolygon("AUX_V", "F.Cu", ((11.0, -0.5), (13.0, -0.5), (13.0, 1.5), (11.0, 1.5)))
    ]
    if include_shield:
        b.components.append(Component("J2", "conn", "F.Cu", 9.5, 4.0, value="Conn_Shielded"))
        b.pads.extend(
            [
                Pad("J2", "1", "SEC_V", "F.Cu", 9.5, 3.0, 0.4, 0.4),
                Pad("J2", "2", "GND", "F.Cu", 9.5, 4.0, 0.4, 0.4),
                Pad("J2", "3", "SHLD", "F.Cu", 9.5, 9.0, 0.4, 0.4),
            ]
        )
        b.traces.append(TraceSegment("SHLD", "F.Cu", (8.0, 9.0), (11.0, 9.0), 0.2))
    return b


@pytest.mark.parametrize(
    ("label", "isolated"),
    [("ISO DC/DC", True), ("DC/DC", False), ("NON-ISO DC/DC", False), ("ISO_CTRL", False)],
)
def test_converter_barrier_description_with_guard_return(label, isolated):
    b = _isolated_domain_board()
    b.components[0] = replace(b.components[0], value=label, pin_functions={})
    pairs = {tuple(r["nets"]) for r in audit(b)["functional_space"]["isolation"]}
    assert (("PRI_V", "SEC_V") in pairs) == isolated
    assert (("EARTH", "PRI_V") in pairs) != isolated


def test_isolated_converter_domains_exclude_same_side_and_cover_secondary():
    b = _isolated_domain_board()
    rows = audit(b)["functional_space"]["isolation"]
    pairs = {tuple(r["nets"]) for r in rows}
    expected = {
        ("AUX_V", "EARTH"),
        ("AUX_V", "PRI_V"),
        ("EARTH", "GND"),
        ("EARTH", "SEC_V"),
        ("GND", "PRI_V"),
        ("PRI_V", "SEC_V"),
    }
    assert pairs == expected
    assert ("EARTH", "PRI_V") not in pairs
    assert ("GND", "SEC_V") not in pairs

    # --isolation-mm must pass cross-barrier pairs without falsely blocking 0.6 mm same-side pitch.
    checked = audit(b, space_options={"isolation_mm": 4.0})["functional_space"]["isolation"]
    assert all(r["status"] == "pass" and r["inferred"] for r in checked)

    # Explicit --isolate overrides --isolation-mm and can also check a same-domain pair explicitly.
    override = audit(
        b,
        space_options={
            "isolation_mm": 4.0,
            "isolate": [["PRI_V", "SEC_V", 8.0], ["EARTH", "PRI_V", 0.3]],
        },
    )["functional_space"]["isolation"]
    by_pair = {tuple(r["nets"]): r for r in override}
    assert by_pair[("PRI_V", "SEC_V")]["status"] == "blocked"
    assert not by_pair[("PRI_V", "SEC_V")]["inferred"]
    assert by_pair[("EARTH", "PRI_V")]["status"] == "pass"
    assert not by_pair[("EARTH", "PRI_V")]["inferred"]
    assert by_pair[("GND", "PRI_V")]["status"] == "pass"
    assert by_pair[("GND", "PRI_V")]["inferred"]


def test_three_domain_isolation_and_optocoupler_ycap_barriers():
    # Three domains: Primary (PRI_V, EARTH) + Secondary (SEC_V, GND) + independent SHLD
    # (even when SHLD sits on a shielded secondary connector J2).
    b = _isolated_domain_board(include_shield=True)
    b.polygons.clear()
    rows = audit(b)["functional_space"]["isolation"]
    pairs = {tuple(r["nets"]) for r in rows}
    expected = {
        ("EARTH", "GND"),
        ("EARTH", "SEC_V"),
        ("GND", "PRI_V"),
        ("PRI_V", "SEC_V"),
        ("EARTH", "SHLD"),
        ("PRI_V", "SHLD"),
        ("GND", "SHLD"),
        ("SEC_V", "SHLD"),
    }
    assert pairs == expected

    # Non-converter barrier: optocoupler + safety Y-capacitor separates two domains cleanly,
    # while a crystal designator Y1 on side B is NOT misclassified as a safety Y1 barrier.
    b2 = base()
    b2.components = [
        Component("U2", "opto", "F.Cu", 5, 0, value="PC817"),
        Component("CY1", "ycap", "F.Cu", 5, 3, value="2.2nF Y1"),
        Component("C10", "cap", "F.Cu", 1, 0, value="100nF"),
        Component("C11", "cap", "F.Cu", 9, 0, value="100nF"),
        Component("Y1", "xtal", "F.Cu", 11, 2, value="16MHz"),
        Component("C12", "cap", "F.Cu", 11, 0, value="18pF"),
    ]
    b2.pads = [
        Pad("U2", "1", "A_VDD", "F.Cu", 2.0, 0.0, 0.4, 0.4),
        Pad("U2", "2", "ISOGND", "F.Cu", 2.0, 1.0, 0.4, 0.4),
        Pad("U2", "3", "GND", "F.Cu", 8.0, 1.0, 0.4, 0.4),
        Pad("U2", "4", "B_VDD", "F.Cu", 8.0, 0.0, 0.4, 0.4),
        Pad("CY1", "1", "ISOGND", "F.Cu", 2.0, 3.0, 0.4, 0.4),
        Pad("CY1", "2", "GND", "F.Cu", 8.0, 3.0, 0.4, 0.4),
        Pad("C10", "1", "A_VDD", "F.Cu", 0.5, 0.0, 0.4, 0.4),
        Pad("C10", "2", "ISOGND", "F.Cu", 0.5, 1.0, 0.4, 0.4),
        Pad("C11", "1", "B_VDD", "F.Cu", 9.5, 0.0, 0.4, 0.4),
        Pad("C11", "2", "GND", "F.Cu", 9.5, 1.0, 0.4, 0.4),
        Pad("Y1", "1", "XTAL_P", "F.Cu", 11.0, 2.0, 0.4, 0.4),
        Pad("Y1", "2", "XTAL_N", "F.Cu", 11.0, 3.0, 0.4, 0.4),
        Pad("C12", "1", "XTAL_P", "F.Cu", 11.0, 0.0, 0.4, 0.4),
        Pad("C12", "2", "GND", "F.Cu", 11.0, 1.0, 0.4, 0.4),
    ]
    b2.traces = [
        TraceSegment("A_VDD", "F.Cu", (0.5, 0.0), (2.0, 0.0), 0.2),
        TraceSegment("ISOGND", "F.Cu", (0.5, 1.0), (2.0, 1.0), 0.2),
        TraceSegment("B_VDD", "F.Cu", (8.0, 0.0), (9.5, 0.0), 0.2),
        TraceSegment("GND", "F.Cu", (8.0, 1.0), (11.0, 1.0), 0.2),
        TraceSegment("XTAL_P", "F.Cu", (11.0, 0.0), (11.0, 2.0), 0.2),
    ]
    opto_pairs = {tuple(r["nets"]) for r in audit(b2)["functional_space"]["isolation"]}
    assert opto_pairs == {
        ("A_VDD", "B_VDD"),
        ("A_VDD", "GND"),
        ("A_VDD", "XTAL_N"),
        ("A_VDD", "XTAL_P"),
        ("B_VDD", "ISOGND"),
        ("GND", "ISOGND"),
        ("ISOGND", "XTAL_N"),
        ("ISOGND", "XTAL_P"),
    }
