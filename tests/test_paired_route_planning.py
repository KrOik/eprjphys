"""Exercise grouped plugin requests and fabrication bounds on anonymous pad banks."""

from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardDesignRules, NetInfo, Pad
from eprjphys.mcp.schemas.remedy import RemedyAnchorsRequest
from eprjphys.patching.anchor_geometry import _grid_dimension
from eprjphys.patching.anchor_router import (
    AnchorRouteConfig,
    SpanConstraint,
    SpanSpec,
    _opposed_leads,
    _ResolvedDiffEndpoint,
    plan_anchor_routes,
)
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.connection_patterns import bind_pattern, discover_patterns
from eprjphys.solvers.diff_geometry_rules import with_declared_pairs
from test_anchor_span_router import _make_4layer_board
from test_connection_patterns import _board


def _groups():
    groups, parts = [], []
    for i in (1, 2):
        p, n = f"CAN{i}_H", f"CAN{i}_L"
        for ref, x, desc in (("U", 2, "transceiver"), ("R", 8, "120R"), ("J", 15, "connector")):
            parts.append((f"{ref}{i}", x, desc, [("1", p, 4 * i), ("2", n, 4 * i + 1)]))
        groups.append(
            dict(
                from_p=f"U{i}.1",
                from_n=f"U{i}.2",
                tap_p=f"R{i}.1",
                tap_n=f"R{i}.2",
                to_p=f"J{i}.1",
                to_n=f"J{i}.2",
                reference="GND",
            )
        )
    parts.append(("C1", 5, "filter", [("1", "GND", 1)]))
    return _board(parts), dict(kind="channels", template="inline-pair", groups=groups)


@pytest.mark.parametrize(
    "positive,negative", [("CAN1_H", "CAN1_L"), ("485A", "485B"), ("USB_DP", "USB_DM")]
)
def test_cross_pair_resistor_is_a_review_hint_and_never_a_series_recipe(positive, negative):
    board = _board(
        [
            ("U1", 2, "transceiver", [("1", positive, 4), ("2", negative, 6)]),
            ("R7", 4, "120R", [("1", negative, 6), ("2", positive, 4)]),
        ]
    )
    (hint,) = discover_patterns(board)["matches"]
    assert hint["kind"] == "differential" and hint["reason"] == "check_cross_pair_termination"
    assert dict(zip(hint["nets"], hint["lands"], strict=True)) == {
        positive: "R7.2",
        negative: "R7.1",
    }
    assert "recipe" not in hint
    with pytest.raises(ValueError, match="cross-pair"):
        bind_pattern(board, dict(kind="series", part="R7", pins=["U1.1", "U1.2"]))


def test_two_separate_pairs_do_not_imply_a_termination():
    board, _ = _groups()
    board.pads = [
        replace(p, net="CAN2_H") if (p.refdes, p.pin) == ("R1", "2") else p for p in board.pads
    ]
    by_ref = {row["part"]: row for row in discover_patterns(board)["matches"]}
    assert by_ref["R1"]["kind"] == "series"
    assert by_ref["R2"]["kind"] == "differential"


def test_remaining_pad_groups_are_bounded_and_unresolved_is_not_connected():
    from eprjphys.patching.anchor_search import _pad_coverage

    pads = [Pad("J1", str(i), "P", "TopLayer", i, 5, 0.4, 0.4) for i in range(1, 28)]
    pads.append(replace(pads[0], refdes="U1", is_placeholder=True))
    board = _make_4layer_board(pads=pads)
    by_net = {r["net"]: r for r in _pad_coverage(board, {"P", "N"})["nets"]}
    assert by_net["N"]["status"] == "unchecked"
    assert by_net["P"]["status"] == "unchecked" and by_net["P"]["unresolved"] == ["U1.1"]
    assert by_net["P"]["group_count"] == 27 and by_net["P"]["omitted_count"] == 19
    assert len(by_net["P"]["groups"]) == 8


def test_oscillator_pin_conflict_does_not_suggest_moving_a_crystal_body():
    from test_anchor_span_router import _usb_config

    board = _make_4layer_board(
        pads=[
            Pad("U1", "1", "USB_DP", "TopLayer", 10.0, 20.4, 0.3, 0.3),
            Pad("U1", "2", "USB_DM", "TopLayer", 10.0, 19.6, 0.3, 0.3),
            Pad("U1", "3", "OSC_IN", "TopLayer", 10.0, 21.5, 0.3, 0.3),
        ]
    )
    cfg = _usb_config(search_budget=1)
    span = replace(cfg.spans[0], start_endpoint="U1.1,U1.2")
    plan = plan_anchor_routes(board, replace(cfg, spans=(span,)))
    assert plan.status == "blocked"
    advice = plan.search["recommendations"]
    osc = next(row for row in advice if row.get("source_pin") == "U1.3")
    assert osc["action"] == "check_oscillator_pin_and_escape"
    assert osc["source_net"] == "OSC_IN" and osc["deficit_mm"] > 0


def test_short_opposed_gathers_reserve_bore_and_straight_section():
    def endpoint(x, spacing, size, bore=0):
        return _ResolvedDiffEndpoint(
            (x, 0),
            "F.Cu",
            Pad("J1", "1", "P", "F.Cu", x, spacing / 2, size, size, bore),
            Pad("J1", "2", "N", "F.Cu", x, -spacing / 2, size, size, bore),
        )

    start, end = endpoint(0, 1.5, 0.8), endpoint(2.4, 2.5, 1.7, 1.0)
    a, b = _opposed_leads(start, end, 0.91, 0.6)
    assert 0.30 <= a < 0.65 * 0.8 and 0.50 <= b < 0.65 * 1.7
    assert a + b + 0.295 + 0.795 + 0.3 == pytest.approx(2.4)
    assert _opposed_leads(end, start, 0.91, 0.6) == pytest.approx((b, a))
    for x in [1.0, 9.0]:
        assert _opposed_leads(start, endpoint(x, 2.5, 1.7, 1), 0.91, 0.6) == (None, None)
    skewed = replace(end, pad_p=replace(end.pad_p, x_mm=2.5))
    assert _opposed_leads(start, skewed, 0.91, 0.6) == (None, None)


def test_distinct_pair_channels_export_joint_constraints_and_no_edits():
    board, recipe = _groups()
    report = bind_pattern(board, recipe)
    assert not ({"plan", "preview", "patches"} & report.keys())
    assert report["count"] == 2 and "length_match" not in report["planner"]
    request = report["planner"]["route"]
    assert request["call_via"] == "eprjphys_kit_write"
    spans = RemedyAnchorsRequest(board_path="x.epro2", **request["arguments"]).spans
    assert len(spans) == len({s.span_id for s in spans}) == 4
    assert spans[0].end_endpoint == spans[1].start_endpoint == "R1.1,R1.2"
    assert spans[2].nets == spans[3].nets == ["CAN2_H", "CAN2_L"]
    assert all(s.constraints.tune_allowed is False for s in spans)
    with pytest.raises(ValueError, match="Joint preview"):
        bind_pattern(board, dict(recipe, width_mm=0.25))
    # Sharing the same physical pair between two views must not generate duplicate copper.
    for i, p in enumerate(board.pads):
        board.pads[i] = replace(p, net=p.net.replace("CAN2", "CAN1"))
    repeated = bind_pattern(board, recipe)
    assert "route" not in repeated["planner"] and "shared_nets" in repeated["planner"]["reason"]


def test_custom_channel_through_roles_must_be_bound_per_device():
    board, recipe = _groups()
    request = dict(
        recipe,
        template=[
            dict(
                kind="differential",
                pins=["from_p", "to_p", "from_n", "to_n"],
                through=["tap_p", "tap_n"],
                reference="reference",
            )
        ],
    )
    assert bind_pattern(board, request) == bind_pattern(board, recipe)
    request["groups"][1]["tap_n"] = "R1.2"
    with pytest.raises(ValueError, match=r"groups\[1\]"):
        bind_pattern(board, request)


@pytest.mark.parametrize("name", ["gate-drive", "gate-resistor"])
def test_gate_connection_includes_the_corresponding_source_return(name):
    parts = [
        ("U1", 3, "driver", [("1", "DRIVE", 3), ("2", "SW", 5)]),
        (
            "Q1",
            10,
            "MOSFET",
            [("1", "DRIVE" if name == "gate-drive" else "GATE", 3), ("2", "SW", 5)],
        ),
        ("Q2", 18, "MOSFET", [("1", "OTHER", 3), ("2", "SW", 5)]),
    ]
    group = {"drive": "U1.1", "return": "U1.2", "gate": "Q1.1", "source": "Q1.2"}
    if name == "gate-resistor":
        group["resistor"] = "R1"
        parts.append(("R1", 7, "22R", [("1", "DRIVE", 3), ("2", "GATE", 5)]))
    board = _board(parts)
    spec = dict(kind="channels", template=name, groups=[group])
    report = bind_pattern(board, spec)
    assert [r["kind"] for r in report["results"]] == [
        "link" if name == "gate-drive" else "series",
        "link",
    ]
    group["source"] = "Q2.2"
    with pytest.raises(ValueError, match="driver and switch"):
        bind_pattern(board, spec)


def test_solver_uses_writer_precision_without_relaxing_minima():
    from test_anchor_span_router import _usb_config

    board = _make_4layer_board()
    board.design_rules = BoardDesignRules(min_trace_width_mm=0.127, min_clearance_mm=0.15200122)
    config = _usb_config(search_budget=1)
    plan = plan_anchor_routes(board, config)
    assert plan.status == "planned" and plan.rule_check_passed
    assert plan.spans[0].gap_mm == 0.1521
    assert _grid_dimension(0.127001, 0.127001) == 0.1271
    for value in [0.152, 0.15200121]:
        constraints = SpanConstraint(tune_allowed=False, gap_mm=value)
        spec = replace(config.spans[0], constraints=constraints)
        blocked = plan_anchor_routes(board, replace(config, spans=(spec,)))
        assert blocked.status == "blocked" and "PAIR_FAB_LIMIT" in blocked.search["rejections"]
        assert not blocked.patches


def test_naming_independent_pair_stays_together_during_the_si_check():
    names = ("CAN1_H", "CAN1_L")
    board = _make_4layer_board(nets={n: NetInfo(n, is_high_speed=True) for n in names})
    span = SpanSpec(
        "bus",
        nets=names,
        pair="physical",
        start_endpoint=(10, 20),
        end_endpoint=(30, 20),
        constraints=SpanConstraint(tune_allowed=False),
    )
    cfg = AnchorRouteConfig(spans=(span,))
    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "planned" and plan.rule_check_passed
    routed, report = apply_patches_to_geometry(board, plan.patches)
    assert not report.skipped_patches and {t.net for t in routed.traces} == set(names)
    routed.traces.extend(
        [replace(t, net="USB_DP" if t.net == names[0] else "USB_DM") for t in list(routed.traces)]
    )
    assert {tuple(p[1:]) for p in with_declared_pairs(routed, [("physical", *names)])} >= {
        names,
        ("USB_DP", "USB_DM"),
    }
    conflicting = replace(span, span_id="dup", nets=("CAN1_H", "OTHER"))
    blocked = plan_anchor_routes(board, replace(cfg, spans=(span, conflicting)))
    assert blocked.status == "blocked" and not blocked.patches
