"""Read-only group transforms must fail as a unit on incomplete or unsafe evidence."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    KeepoutRegion,
    Pad,
    TraceSegment,
)
from eprjphys.solvers.repeat_placement import repeat_placement

TOP = "Top Layer"


def _channel(board, n, x, y, turn=0):
    # Template is centered at x,y. Remaining channels start with both passives outside.
    poses = [(x, y, turn), (x + 4, y, 0), (x - 4, y, 0)]
    if n > 1:
        poses[1:] = [(x + 4, -5, 0), (x - 4, -5, 0)]
    for prefix, pose, nets in zip(
        ("U", "C", "R"),
        poses,
        [(f"OUT{n}", "VCC"), (f"OUT{n}", "GND"), ("VCC", "GND")],
        strict=True,
    ):
        ref = f"{prefix}{n}"
        px, py, angle = pose
        board.components.append(Component(ref, ref, TOP, px, py, angle, footprint=prefix))
        for i, net in enumerate(nets):
            delta = i - 0.5
            dx, dy = (0, delta) if angle == 90 else (delta, 0)
            board.pads.append(Pad(ref, str(i + 1), net, TOP, px + dx, py + dy, 0.5, 0.5))


@pytest.fixture
def board():
    b = BoardGeometry("channels", outline=BoardOutline(((0, 0), (60, 0), (60, 30), (0, 30))))
    _channel(b, 1, 10, 10)
    _channel(b, 2, 30, 10, 90)
    _channel(b, 3, 50, 10)
    return b


def _recipe(n=2):
    return dict(kind="repeat-placement", roles=[[f"{s}1", f"{s}{n}"] for s in "UCR"], gap_mm=0.2)


def _run(board, recipe=None, **locks):
    placement = {p.refdes: dict(locked=locks.get(p.refdes, False)) for p in board.components}
    return repeat_placement(board, recipe or _recipe(), placement=placement)


def _reject(result, reason, status="blocked"):
    assert result["status"] == status and result["moves"] == []
    assert any(reason in r for r in result["reasons"]), result


@pytest.fixture
def with_blank(board):
    for idx in (1, 4):
        c = board.components[idx]
        board.components[idx] = replace(
            c, attributes={"model": "FILTER-3"}, pin_functions={"1": "IN", "2": "GND"}
        )
        board.pads.append(Pad(c.refdes, "3", "", TOP, c.x_mm, c.y_mm + 1, 0.4, 0.4))
    return board


def test_matching_blanks_remain_unmapped_during_replay(with_blank):
    original = deepcopy(with_blank)
    result = json.loads(json.dumps(_run(with_blank)))
    assert result["status"] == "candidate" and result["unmapped_pin_pairs"] == [["C1.3", "C2.3"]]
    assert "Verify each pin" in result["scope"]
    assert with_blank == original
    # Replay only the poses, leaving all electrical data untouched.
    for move in result["moves"]:
        ref, x, y = move["ref"], move["x_mm"], move["y_mm"]
        i = next(i for i, c in enumerate(with_blank.components) if c.refdes == ref)
        old = with_blank.components[i]
        assert move["angle_deg"] == 90 and old.angle_deg == 0
        with_blank.components[i] = replace(old, x_mm=x, y_mm=y, angle_deg=90)
        for j, p in enumerate(with_blank.pads):
            if p.refdes == ref:
                with_blank.pads[j] = replace(
                    p, x_mm=x - (p.y_mm - old.y_mm), y_mm=y + (p.x_mm - old.x_mm)
                )
    replay = _run(with_blank)
    assert replay["status"] == "unchanged" and not replay["moves"]
    assert replay["unmapped_pin_pairs"] == result["unmapped_pin_pairs"]
    assert with_blank.pads[-1].net == with_blank.pads[-2].net == ""


@pytest.mark.parametrize("net", ["", "NC"])
def test_blank_land_still_blocks_copper_at_destination(with_blank, net):
    for j in (-1, -2):
        with_blank.pads[j] = replace(with_blank.pads[j], net=net)
    assert _run(with_blank)["status"] == "candidate"
    with_blank.traces.append(TraceSegment("FOREIGN", TOP, (29, 14), (28, 14), 0.2))
    _reject(_run(with_blank), "copper_conflict C2")
    if net:
        with_blank.traces[0] = TraceSegment("NC", TOP, (14, 11), (14, 12), 0.2)
        _reject(_run(with_blank), "unverified_nc_contact C1")


@pytest.mark.parametrize(
    "change",
    [
        dict(attributes={}),
        dict(attributes={"model": "OTHER"}),
        dict(pin_functions={"1": "OUT", "2": "GND"}),
        dict(part_class="other"),
    ],
)
def test_blank_pins_require_same_device_and_functions(with_blank, change):
    with_blank.components[4] = replace(with_blank.components[4], **change)
    _reject(_run(with_blank), "unassigned_net", "unknown")


def test_blank_is_not_a_binding_and_cannot_override_function(with_blank):
    with_blank.pads[-1] = replace(with_blank.pads[-1], net="GND")
    _reject(_run(with_blank), "unassigned_net", "unknown")
    with_blank.pads[-1] = replace(with_blank.pads[-1], net="")
    for idx in (1, 4):
        with_blank.components[idx] = replace(with_blank.components[idx], pin_functions={"3": "EN"})
    _reject(_run(with_blank), "unassigned_net", "unknown")
    for idx in (1, 4):
        with_blank.components[idx] = replace(with_blank.components[idx], pin_functions={})
    for idx in (3, 9):
        with_blank.pads[idx] = replace(with_blank.pads[idx], net="")
    _reject(_run(with_blank), "insufficient_assigned_pins", "unknown")


def test_rotate_and_translate_independently(board):
    original = deepcopy(board)
    result = _run(board, U2=True)
    assert result["status"] == "candidate"
    assert result["moves"] == [
        dict(ref="C2", x_mm=30, y_mm=14, angle_deg=90),
        dict(ref="R2", x_mm=30, y_mm=6, angle_deg=90),
    ]
    third = _run(board, _recipe(3))
    assert third["moves"] == [
        dict(ref="C3", x_mm=54, y_mm=10, angle_deg=0),
        dict(ref="R3", x_mm=46, y_mm=10, angle_deg=0),
    ]
    assert board == original
    recipe = _recipe()
    recipe["roles"][1:] = recipe["roles"][1:][::-1]
    assert _run(board, recipe)["moves"] == result["moves"][::-1]


def test_simultaneous_actions_and_idempotence(board):
    # Exchange the two staging positions. Each destination is currently occupied.
    for j, x in ((7, 46), (8, 54)):
        board.components[j] = replace(board.components[j], x_mm=x, y_mm=10)
        for k in range(2):
            board.pads[2 * j + k] = replace(board.pads[2 * j + k], x_mm=x + k - 0.5, y_mm=10)
    assert _run(board, _recipe(3))["status"] == "candidate"
    for j, x in ((7, 54), (8, 46)):
        board.components[j] = replace(board.components[j], x_mm=x)
        for k in range(2):
            board.pads[2 * j + k] = replace(board.pads[2 * j + k], x_mm=x + k - 0.5)
    result = _run(board, _recipe(3))
    assert result["status"] == "unchanged" and not result["moves"]


def test_missing_or_repeated_roles(board):
    recipe = _recipe()
    recipe["roles"][-1][1] = "C2"
    _reject(_run(board, recipe), "repeated_reference")
    board.components.append(board.components[4])
    _reject(_run(board), "Ambiguous", "unknown")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (dict(dnp=True), "dnp"),
        (dict(layer="Bottom Layer"), "different_faces"),
        (dict(footprint="other"), "footprint_mismatch"),
    ],
)
def test_component_identity(board, change, reason):
    board.components[4] = replace(board.components[4], **change)
    _reject(_run(board), reason)


@pytest.mark.parametrize(
    ("change", "reason", "status"),
    [
        (dict(is_placeholder=True), "incomplete_geometry", "unknown"),
        (dict(pin="2"), "Ambiguous", "unknown"),
        (dict(pin="3"), "pin_mismatch", "blocked"),
        (dict(width_mm=0.3), "land_mismatch", "blocked"),
        (dict(x_mm=34.2), "land_mismatch", "blocked"),
        (dict(x_mm=34.5), "unresolved_hulls", "unknown"),
        (dict(net="NC"), "unassigned_net", "unknown"),
        (dict(net="OTHER"), "net_mapping_conflict", "blocked"),
    ],
)
def test_pin_identity_and_net_split(board, change, reason, status):
    board.pads[8] = replace(board.pads[8], **change)
    _reject(_run(board), reason, status)


def test_merge_and_global_rail_swap(board):
    board.pads[4] = replace(board.pads[4], net="DIFFERENT")
    board.pads[10] = replace(board.pads[10], net="OUT2")
    _reject(_run(board), "net_mapping_conflict")
    for j in range(6, 12):
        p = board.pads[j]
        board.pads[j] = replace(p, net={"VCC": "GND", "GND": "VCC"}.get(p.net, p.net))
    _reject(_run(board), "net_role_mismatch")


def test_lock_evidence(board):
    _reject(_run(board, R2=True), "locked R2")
    _reject(_run(board, R2=None), "lock_state R2", "unknown")
    _reject(repeat_placement(board, _recipe(), placement={}), "lock_state", "unknown")


def test_keepout_and_board_cutout(board):
    area = ((29, 13), (31, 13), (31, 15), (29, 15))
    board.keepouts.append(KeepoutRegion(TOP, area))
    _reject(_run(board), "keepout C2")
    board.keepouts.clear()
    board.outline = replace(board.outline, cutouts_mm=(area,))
    _reject(_run(board), "overhang C2")
    board.outline = None
    _reject(_run(board), "board_outline", "unknown")


def test_source_is_required_and_neighbors_are_checked(board):
    board.parse_warnings.append("approximate outline")
    _reject(_run(board), "board_outline", "unknown")
    board.parse_warnings.clear()
    board.outline = BoardOutline(((7, 0), (60, 0), (60, 30), (7, 30)))
    _reject(_run(board), "overhang R1")
    board.outline = BoardOutline(((0, 0), (60, 0), (60, 30), (0, 30)))
    board.components.append(Component("X", "X", TOP, 30, 14))
    board.pads.append(Pad("X", "1", "SIG", TOP, 30, 14, 0.5, 0.5))
    _reject(_run(board), "hull_overlap C2")
    board.pads[-1] = replace(board.pads[-1], x_mm=30.69)
    _reject(_run(board), "body_gap C2")


@pytest.mark.parametrize(
    ("net", "x", "y", "reason"),
    [
        ("OUT2", 33.5, -5, "lost_contact"),
        ("OTHER", 33.5, -5, "routed"),
        ("SIG", 30, 13.5, "copper_conflict"),
        ("OUT2", 30, 13.5, "new_contact"),
    ],
)
def test_fixed_copper(board, net, x, y, reason):
    board.traces.append(TraceSegment(net, TOP, (x, y), (x + 2, y), 0.1))
    _reject(_run(board), reason)


@pytest.mark.parametrize(
    "patch", [dict(roles=[]), dict(gap_mm=-1), dict(gap_mm=True), dict(mirror=True)]
)
def test_invalid_recipe(board, patch):
    with pytest.raises(ValueError):
        _run(board, _recipe() | patch)
