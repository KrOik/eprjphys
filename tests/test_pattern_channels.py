"""Reusable roles must survive pin-order changes without inheriting another channel's nets."""

from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.solvers.connection_patterns import bind_pattern, compare_patterns
from test_connection_patterns import _board


@pytest.fixture
def channels():
    board = _board(
        [
            ("U1", 5, "LDO", [("1", "GND", 4), ("2", "VIN", 3), ("3", "V1", 5)]),
            ("C1", 3, "1uF", [("1", "VIN", 3), ("2", "GND", 4)]),
            ("C2", 7, "1uF", [("1", "GND", 4), ("2", "V1", 5)]),
            ("U7", 15, "LDO", [("1", "GND", 4), ("3", "VIN", 3), ("2", "V7", 5)]),
            ("C10", 13, "1uF", [("1", "GND", 4), ("2", "VIN", 3)]),
            ("C13", 17, "1uF", [("1", "V7", 5), ("2", "GND", 4)]),
        ]
    )
    return board, dict(
        kind="channels",
        template="ldo",
        groups=[
            dict(vin="U1.2", vout="U1.3", gnd="U1.1", cin="C1", cout="C2"),
            dict(vin="U7.3", vout="U7.2", gnd="U7.1", cin="C10", cout="C13"),
        ],
    )


def test_ldo_template_rebinds_distinct_pinouts_and_orientations(channels):
    board, recipe = channels
    original = deepcopy((board, recipe))
    report = bind_pattern(board, recipe)
    assert (board, recipe) == original
    assert report["groups"] == 2 and report["count"] == 4
    assert [r["group"] for r in report["results"]] == [0, 0, 1, 1]
    last = report["results"][-1]
    assert last["recipe"] == dict(kind="bypass", part="C13", pins=["U7.2", "U7.1"])
    assert last["cases"][0]["links"] == [("U7.2", "C13.1"), ("C13.2", "U7.1")]
    assert all(not r["cases"][0]["loop"]["complete"] for r in report["results"])
    assert "plan" not in report and "preview" not in report
    board.pads.reverse()
    assert bind_pattern(board, recipe) == report
    assert compare_patterns(report, report)["actions"] == ["incomplete"] * 4


def test_joint_ldo_preview_uses_all_four_loops_or_none(channels):
    board, recipe = channels
    undersized = bind_pattern(board, dict(recipe, width_mm=0.01))["preview"]
    assert undersized["reasons"] == ["minimum_trace_width"] and not undersized["lines"]
    joint = dict(recipe, width_mm=0.25)
    original = deepcopy(board)
    preview = bind_pattern(board, joint)["preview"]
    assert preview["status"] == "candidate", preview
    assert len(preview["lines"]) == 8
    assert board == original
    board.pads[-1] = replace(board.pads[-1], layer="B.Cu")
    failed = bind_pattern(board, joint)["preview"]
    assert failed["status"] == "blocked"
    assert failed["lines"] == []


def test_custom_template_resolves_only_named_fields(channels):
    board, _ = channels
    template = [
        {"kind": "bypass", "part": "decap", "pins": ["power", "return"]},
        {"kind": "link", "pins": ["return", "other"]},
    ]
    groups = [dict(decap="C10", power="U7.3", other="C13.2", **{"return": "U7.1"})]
    request = dict(kind="channels", template=template, groups=groups)
    result = bind_pattern(board, request)
    assert [row["recipe"] for row in result["results"]] == [
        {"kind": "bypass", "part": "C10", "pins": ["U7.3", "U7.1"]},
        {"kind": "link", "pins": ["U7.1", "C13.2"]},
    ]
    with pytest.raises(ValueError, match=r"groups\[0\]"):
        bind_pattern(board, dict(request, groups=[{**groups[0], "extra": "U1"}]))
    template[1]["pins"][1] = "U1.1"
    with pytest.raises(ValueError, match=r"groups\[0\]"):
        bind_pattern(board, request)


@pytest.mark.parametrize(
    "edit",
    [
        {"gnd": "U1.1"},
        {"vin": "U7.2"},
        {"cout": "C10"},
        {"cout": "C2"},
        {"vin": "U7.404"},
        {"vin": False},
        {"vin": ""},
        {"unknown": "X"},
    ],
)
def test_ldo_never_uses_a_partial_or_wrong_group(channels, edit):
    board, recipe = channels
    recipe["groups"][1].update(edit)
    with pytest.raises(ValueError, match=r"groups\[1\]"):
        bind_pattern(board, recipe)


@pytest.mark.parametrize(
    "edit",
    [
        {"groups": []},
        {"template": []},
        {"template": "unknown"},
        {"template": [{}]},
        {"template": [{"kind": "link", "pins": [[], "abc"]}]},
        {"template": [{"kind": "link", "pins": ["vin", "gnd"], "width_mm": 0.3}]},
        {"clearance_mm": 0.1},
        {"x": "bad"},
    ],
)
def test_channels_validate_templates(channels, edit):
    board, recipe = channels
    with pytest.raises(ValueError):
        bind_pattern(board, dict(recipe, **edit))


def test_channels_reject_repetition_excess_and_dnp(channels):
    board, recipe = channels
    for multiple in (2, 17):
        with pytest.raises(ValueError):
            bind_pattern(board, dict(recipe, groups=recipe["groups"] * multiple))
    board.components[-1] = replace(board.components[-1], dnp=True)
    with pytest.raises(ValueError, match=r"groups\[1\] template\[1\]"):
        bind_pattern(board, recipe)
