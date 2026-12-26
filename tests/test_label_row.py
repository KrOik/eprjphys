"""Silkscreen rows are ordered anchor observations, never electrical links."""

from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardGeometry, Component, Pad, SilkscreenText, StackupLayer
from eprjphys.solvers.connection_patterns import bind_pattern, compare_patterns
from eprjphys.solvers.label_row import check_label_row
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.pad_probes import PadIndex

RECIPE = dict(
    kind="label-row",
    layer="Bottom Silkscreen Layer",
    axis="-y",
    bounds_mm=[9, -12, 11, 2],
    pins=["J3.3", "J3.2", "J3.1"],
    labels=["GND", "5V", "GND"],
)


@pytest.fixture
def board():
    b = BoardGeometry(
        "Labels",
        stackup=[StackupLayer("F.Cu", 1, "copper", 35e-6, layer_id=1)],
        components=[Component("J3", "id", "F.Cu", 8, -4)],
    )
    for pin, net, y in [("1", "GND", -8), ("2", "+5V", -4), ("3", "GND", -2)]:
        b.pads.append(Pad("J3", pin, net, "F.Cu", 8, y, 0.6, 0.6))
        b.silkscreen_texts.append(SilkscreenText(RECIPE["layer"], net.strip("+"), 9, y + 0.1, 1))
    return b


def check(board, **overrides):
    return check_label_row(PadIndex(board), LayoutContext(board), dict(RECIPE, **overrides))


@pytest.mark.parametrize("axis", ["x", "-x", "y", "-y"])
def test_board_coordinates_are_independent_of_face_and_record_order(board, axis):
    if axis.endswith("x"):
        board.pads = [replace(p, x_mm=p.y_mm, y_mm=p.x_mm) for p in board.pads]
        board.silkscreen_texts = [
            replace(t, x_mm=t.y_mm, y_mm=t.x_mm) for t in board.silkscreen_texts
        ]
    t = board.silkscreen_texts[0]
    board.silkscreen_texts.extend([replace(t, layer="Top Silkscreen Layer"), replace(t, x_mm=50)])
    before = deepcopy(board)
    pins = RECIPE["pins"] if axis.startswith("-") else RECIPE["pins"][::-1]
    recipe = dict(axis=axis, pins=pins, bounds_mm=[-12, -12, 9, 9])
    case = check(board, **recipe)
    assert board == before
    assert case["status"] == "aligned_review"
    assert case["audit_args"] == [] and "planner" not in case
    assert case["links"][1] == ("J3.2", "5V")
    assert case["nets"] == ["GND", "+5V", "GND"]
    assert case["metrics"]["max_axis_offset_mm"] == 0.1
    assert case["rows"][1]["axis_offset_mm"] == (-0.1 if axis.startswith("-") else 0.1)
    board.silkscreen_texts.reverse()
    board.pads.reverse()
    assert check(board, **recipe) == case


@pytest.mark.parametrize(
    ("y", "owner"), [(-2.9, "J3.3"), (-3, None), (-3.1, "J3.2"), (-1, None), (1, None)]
)
def test_local_pitch_and_halfway_ties_including_outer_end(board, y, owner):
    board.silkscreen_texts[-1] = replace(board.silkscreen_texts[-1], y_mm=y)
    case = check(board)
    assert case["rows"][0]["row_owner"] == owner
    assert case["metrics"]["row_errors"] == int(owner != "J3.3")
    assert case["status"] == ("aligned_review" if owner == "J3.3" else "mismatch")


def test_pin_order_and_exact_text_are_independent_of_row_count(board):
    swapped = check(board, pins=RECIPE["pins"][::-1])
    assert swapped["metrics"]["pin_order_errors"] == 2
    assert swapped["status"] == "mismatch"
    changed = check(board, labels=["GND ", "+5V", "gnd"])
    assert changed["metrics"]["text_mismatches"] == 3
    assert changed["status"] == "mismatch"


def test_whole_row_translation_preserves_order_but_loses_correspondence(board):
    before = bind_pattern(board, RECIPE)
    board.pads = [replace(p, y_mm=p.y_mm - 8) for p in board.pads]
    after = bind_pattern(board, RECIPE)
    assert "preview" not in after and "placement_pairs" not in after
    assert compare_patterns(before, after)["action"] == "review_regression"
    (case,) = after["cases"]
    assert case["metrics"]["row_errors"] == 3
    assert case["metrics"]["max_axis_offset_mm"] == 8.1
    assert case["metrics"]["text_mismatches"] == case["metrics"]["pin_order_errors"] == 0


@pytest.mark.parametrize("problem", ["extra", "missing", "anchor_tie", "pad_tie"])
def test_do_not_guess_from_incomplete_or_ambiguous_order(board, problem):
    texts = board.silkscreen_texts
    if problem == "extra":
        texts.append(replace(texts[0], text="OTHER", y_mm=0))
    elif problem == "missing":
        texts.pop()
    elif problem == "anchor_tie":
        texts[0] = replace(texts[0], x_mm=10, y_mm=texts[1].y_mm)
    else:
        board.pads[0] = replace(board.pads[0], x_mm=7, y_mm=board.pads[1].y_mm)
    case = check(board)
    assert case["status"] == "unresolved" and not case["rows"]
    assert case["metrics"]["max_axis_offset_mm"] is None


@pytest.mark.parametrize("problem", ["duplicate", "dnp", "placeholder", "mixed", "missing_land"])
def test_invalid_physical_binding(board, problem):
    p = board.pads[0]
    if problem == "duplicate":
        board.pads.append(p)
    elif problem == "dnp":
        board.components[0] = replace(board.components[0], dnp=True)
    elif problem == "placeholder":
        board.pads[0] = replace(p, is_placeholder=True)
    elif problem == "mixed":
        board.components.append(Component("J4", "id2", "F.Cu", 12, -4))
        board.pads.append(replace(p, refdes="J4", x_mm=12))
    else:
        board.pads[0] = replace(p, width_mm=0)
    with pytest.raises(ValueError):
        check(board, pins=["J3.3", "J3.2", "J4.1"] if problem == "mixed" else RECIPE["pins"])


@pytest.mark.parametrize(
    "invalid",
    [
        dict(axis="z"),
        dict(layer=" "),
        dict(bounds_mm=[1, 0, 0, 1]),
        dict(bounds_mm=[0, 0, float("nan"), 1]),
        dict(labels=["GND"]),
        dict(pins=["J3.1", "J3.2", "J3.1"]),
        dict(width_mm=0.2),
    ],
)
def test_invalid_recipe(board, invalid):
    with pytest.raises(ValueError):
        bind_pattern(board, dict(RECIPE, **invalid))


@pytest.fixture
def nc_board(board):
    board.pads[1] = replace(board.pads[1], net="", drill_mm=0.3)
    board.silkscreen_texts[1] = replace(board.silkscreen_texts[1], text="NC")
    return board


NC_RECIPE = dict(RECIPE, labels=["GND", "NC", "GND"], allow_nc_labels=True)


def test_nc_legend_requires_opt_in_and_preserves_empty_net_for_review(nc_board):
    with pytest.raises(ValueError, match="assigned physical land"):
        check(nc_board, labels=NC_RECIPE["labels"])
    (case,) = bind_pattern(nc_board, NC_RECIPE)["cases"]
    assert case["status"] == "aligned_review"
    assert case["nets"] == ["GND", "", "GND"]
    assert case["unassigned_pins_for_review"] == ["J3.2"]
    assert [r["unassigned_for_review"] for r in case["rows"]] == [False, True, False]
    nc_board.silkscreen_texts[1] = replace(nc_board.silkscreen_texts[1], text="5V")
    (case,) = bind_pattern(nc_board, NC_RECIPE)["cases"]
    assert case["status"] == "mismatch"
    assert case["metrics"]["text_mismatches"] == 1


@pytest.mark.parametrize("net", [None, " ", "No Net", "unconnected-J3.2", "UNKNOWN", "NC", "GND"])
def test_nc_requires_literal_empty_net(nc_board, net):
    nc_board.pads[1] = replace(nc_board.pads[1], net=net)
    with pytest.raises(ValueError, match="empty net"):
        bind_pattern(nc_board, NC_RECIPE)


@pytest.mark.parametrize("expected", ["nc", "NC ", "5V"])
def test_nc_requires_literal_expected_label(nc_board, expected):
    with pytest.raises(ValueError, match="assigned physical land"):
        check(nc_board, labels=["GND", expected, "GND"], allow_nc_labels=True)


@pytest.mark.parametrize("flag", [1, "true", None])
def test_nc_requires_boolean(nc_board, flag):
    with pytest.raises(ValueError, match="boolean"):
        bind_pattern(nc_board, dict(NC_RECIPE, allow_nc_labels=flag))


@pytest.mark.parametrize("problem", ["placeholder", "mechanical", "duplicate"])
def test_nc_still_requires_unique_conductive_land(nc_board, problem):
    p = nc_board.pads[1]
    if problem == "placeholder":
        nc_board.pads[1] = replace(p, is_placeholder=True)
    elif problem == "mechanical":
        nc_board.pads[1] = replace(p, plated=False)
    else:
        nc_board.pads.append(p)
    with pytest.raises(ValueError):
        bind_pattern(nc_board, NC_RECIPE)
