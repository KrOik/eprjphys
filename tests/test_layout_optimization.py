"""Independent circuit and geometry regressions for read-only optimization."""

import copy
import math

import pytest
import shapely as sh

from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad, StackupLayer, TraceSegment
from eprjphys.solvers.layout_audit import SCHEMA, audit, compare
from eprjphys.solvers.layout_choice import select
from eprjphys.solvers.layout_gate import _issues
from eprjphys.solvers.layout_repairs import _widen


def circuit():
    b = BoardGeometry(
        "fixture",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("F.Cu", "B.Cu"))],
        outline=BoardOutline(((-7, -4), (11, -4), (11, 6), (-7, 6))),
    )
    for ref, x, pins, nets in [
        ("Q31", 8, ["G", "S", "D"], ["tick", "local", "power"]),
        ("U90", 0, ["OUT", "HS", "HB"], ["tick", "local", "storage"]),
        ("C82", -5, ["1", "2"], ["local", "storage"]),
    ]:
        b.components.append(
            Component(
                ref,
                "device",
                "F.Cu",
                x,
                0,
                value="1uF" if ref.startswith("C") else "",
                pin_functions={str(i + 1): v for i, v in enumerate(pins)},
            )
        )
        b.pads.extend(
            Pad(ref, str(i + 1), net, "F.Cu", x, i + (ref == "C82"), 0.3, 0.3)
            for i, net in enumerate(nets)
        )
    b.traces = [
        TraceSegment(n, "F.Cu", a, z, 0.2)
        for n, a, z in [
            ("tick", (0, 0), (8, 0)),
            ("local", (-5, 1), (8, 1)),
            ("storage", (-5, 2), (0, 2)),
        ]
    ]
    return b


def test_drive_and_floating_cap_use_closed_copper():
    d = audit(circuit(), routing={"return_gap": 0.25})
    loops = {loop["kind"]: loop for loop in d["functional_loops"]["loops"]}
    assert loops["drive"]["projected_area_mm2"] == pytest.approx(8)
    assert loops["drive"]["total_copper_mm"] == pytest.approx(16)
    assert loops["floating_supply"]["total_copper_mm"] == pytest.approx(10)
    assert any(
        r["kind"] == "reference" and math.hypot(*r["delta_mm"]) > 0.8
        for r in d["repair_plan"]["reroute"]
    )


def test_explicit_limits_are_not_reviews():
    b = circuit()
    opts = dict(loops=["U90.1,Q31.1,Q31.2,U90.2"], max_length=15, max_area=7)
    d = audit(b, loop_options=opts)
    row = d["functional_loops"]["loops"][0]
    assert row["kind"] == "explicit" and set(row["violations"]) == {"area", "length"}
    d.update(
        assembly={"unknown": [], "findings": []},
        copper_loops={"unknown": [], "findings": []},
        native_drc={"failure": "test"},
    )
    assert any(
        state == "blocked" and str(key).startswith("loop_limit/") for _, state, key in _issues(d)
    )
    b.traces.pop(0)
    missing = audit(b, loop_options=opts)
    assert missing["functional_loops"]["loops"][0]["total_copper_mm"] is None
    assert any("open/" in k for k in missing["functional_unknown"])


@pytest.mark.parametrize(
    "opts",
    [
        dict(loops=["Q31.2,Q31.1"]),
        dict(loops=["U90.1,Q31.2,Q31.1,U90.2"]),
        dict(max_area=float("nan")),
        dict(max_length=0),
        dict(max_stretch=0.5),
    ],
)
def test_invalid_scope(opts):
    with pytest.raises(ValueError):
        audit(circuit(), loop_options=opts)


def test_rotation_search_with_body_obstacles_and_lock():
    b = circuit()
    place = {
        ref: dict(
            anchor=(x, 1),
            angle=0,
            locked=False,
            shapes={("F", k): sh.box(x - 0.5, 0, x + 0.5, 3) for k in ("fab", "courtyard")},
        )
        for ref, x in [("C82", -5), ("U90", 0)]
    }

    def move():
        return next(
            m for m in audit(b, placement=place)["repair_plan"]["moves"] if m["ref"] == "C82"
        )

    d = move()
    assert d["tested"] and d["candidates"]
    for item in d["candidates"]:
        assert all(a <= v for a, v in zip(item["after_mm"], d["before_mm"], strict=True))
        assert abs(item["x_mm"]) > 1
    place["C82"]["locked"] = True
    assert move()["reason"] == "locked" and not move()["candidates"]


def candidate(margin, length, tag):
    return dict(
        schema=SCHEMA,
        conditions={"rise": 16},
        board_sha256=tag,
        metrics={"length": length, "margin/feed": margin},
        unknown=[],
        findings=[],
        functional_findings=[],
        functional_unknown=[],
        ampacity={
            "stages": [],
            "unresolved": [],
            "paths": [
                dict(
                    role="feed",
                    source="port",
                    to="load",
                    demand_a=2,
                    margin_a=margin,
                    status="pass" if margin >= 0 else "fail",
                )
            ],
        },
    )


def test_selector_protects_pass_and_checks_all_candidates():
    first = candidate(0.3, 18, "a")
    poor = candidate(-0.2, 10, "b")
    good = candidate(0.3, 15, "c")
    assert compare(first, poor)["decision"] == "unsafe_regression"
    sel = select(poor, [first, good])
    assert sel["pareto"] == [2] and sel["recommended_sha256"] == "c"
    assert len(sel["candidates"][0]["lost_paths"]) == 2
    poor.update(
        assembly={"unknown": [], "findings": []},
        copper_loops={"unknown": [], "findings": []},
        selection=sel,
        native_drc={"failure": "test"},
    )
    assert ("current_regression", "blocked") in [(a, b) for a, b, _ in _issues(poor)]
    with pytest.raises(ValueError):
        select(first, [dict(poor, conditions={})])


def test_conditional_metal_and_missing_coverage_never_create_a_gain():
    old = candidate(-1, 4, "a")
    old["ampacity"]["paths"][0]["multilayer"] = {"ideal_sum_a": 2.1}
    new = copy.deepcopy(old)
    new["ampacity"]["paths"][0]["multilayer"]["ideal_sum_a"] = 1.95
    assert select(new, [old])["recommended_index"] == 1
    new["ampacity"]["paths"].clear()
    assert select(new, [old])["recommended_index"] == 1


def test_primary_loss_cannot_hide_behind_assumed_share():
    first = candidate(0.5, 9, "a")
    better = candidate(-0.2, 4, "b")
    for c in [first, better]:
        c["ampacity"]["paths"][0].update(status="unknown", multilayer={"ideal_sum_a": 3.7})
    assert compare(first, better)["decision"] == "unsafe_regression"
    assert select(better, [first])["recommended_index"] == 1


def test_two_disjoint_losses_have_no_safe_choice():
    a, b = candidate(0.5, 9, "a"), candidate(-0.2, 4, "b")
    for c, m in [(a, -0.1), (b, 0.4)]:
        c["ampacity"]["paths"].append(dict(role="aux", demand_a=1, margin_a=m))
    assert select(a, [b])["status"] == "no_safe_choice"


def test_width_plan_uses_layer_metal_and_barrel_witness():
    span = dict(layer="F.Cu", width_mm=0.1, copper_um=35, internal=False)
    path = dict(net="tick", demand_a=3, multilayer=dict(branches=[span, dict(span, copper_um=18)]))
    rows = list(_widen(circuit(), dict(paths=[path], rise_c=10)))
    assert rows[0]["target_mm"] < rows[1]["target_mm"] and rows[0]["share_a"] == 1.5
    assert rows[0]["witness_mm"] == [4.0, 0.0]
    path["multilayer"] = {"spans": [span], "barrels": [dict(proxy_a=0.9, xy_mm=[2, 0])]}
    metal, via = _widen(circuit(), dict(paths=[path], rise_c=10))
    assert metal["target_mm"] > rows[0]["target_mm"] and via["parallel_barrels"] == 4
