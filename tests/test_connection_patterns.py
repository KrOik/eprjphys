"""Connection patterns must survive ref/pose variation without guessing nets or writing."""

import hashlib
import json
import zipfile
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import open_mcp_session
from eprjphys.cli.main import main
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers.connection_patterns import bind_pattern, compare_patterns, discover_patterns


def _board(parts):
    board = BoardGeometry(
        "Patterns",
        stackup=[
            StackupLayer("F.Cu", 1, "copper", 35e-6, layer_id=1),
            StackupLayer("B.Cu", 2, "copper", 35e-6, layer_id=2),
        ],
        outline=BoardOutline(((0, 0), (24, 0), (24, 12), (0, 12))),
    )
    for ref, x, value, pins in parts:
        board.components.append(Component(ref, ref, "F.Cu", x, 4, value=value))
        for pin, net, y in pins:
            board.nets[net] = NetInfo(net)
            board.pads.append(Pad(ref, pin, net, "F.Cu", x, y, 0.6, 0.6))
    return board


@pytest.fixture
def bypass():
    return _board(
        [
            ("U9", 3, "STM32F103C8T6", [("5", "VCC", 3), ("4", "GND", 5)]),
            ("C2", 7, "100nF", [("2", "VCC", 3), ("1", "GND", 5)]),
        ]
    )


def test_bypass_uses_roles_not_pin_numbers_and_remeasures_copper(bypass):
    before = deepcopy(bypass)
    recipe = {"kind": "bypass", "part": "C2", "pins": ["U9.5", "U9.4"]}
    assert discover_patterns(bypass)["matches"][0]["recipe"] == recipe
    a = bind_pattern(bypass, dict(recipe, width_mm=0.25))
    assert a["preview"]["status"] == "candidate"
    assert a["cases"][0]["audit_args"] == ["--functional-loop", "U9.5,C2.2,C2.1,U9.4"]
    assert a["placement_pairs"][0] == {"from_pad": "C2.2", "to_pad": "U9.5"}
    assert not a["cases"][0]["loop"]["complete"]
    assert before == bypass
    bypass.pads.reverse()
    assert bind_pattern(bypass, dict(recipe, width_mm=0.25)) == a
    for row in a["preview"]["lines"]:
        bypass.traces.append(
            TraceSegment(row["net"], row["layer"], *map(tuple, row["points_mm"]), 0.25)
        )
    actual = bind_pattern(bypass, dict(recipe, width_mm=0.25))
    assert actual["cases"][0]["loop"]["complete"]
    assert actual["cases"][0]["loop"]["total_copper_mm"] == 8.0
    assert actual["preview"]["status"] == "already_connected"
    assert actual["preview"]["lines"] == []


def test_ambiguous_shared_supply_never_guesses_nearest_pin(bypass):
    bypass.pads.append(replace(bypass.pads[0], pin="7", x_mm=6))
    (match,) = discover_patterns(bypass)["matches"]
    assert match["reason"] == "select_pins" and "recipe" not in match
    assert match["choices"][0] == ["U9.5", "U9.7"]
    bypass.pads.append(replace(bypass.pads[0], x_mm=2))
    with pytest.raises(ValueError, match="Ambiguous"):
        bind_pattern(bypass, {"kind": "bypass", "part": "C2", "pins": ["U9.5", "U9.4"]})


def test_batch_uses_one_board_and_keeps_order_without_merging_independent_plans(bypass):
    recipes = [
        {"kind": "bypass", "part": "C2", "pins": ["U9.5", "U9.4"], "width_mm": 0.25},
        {"kind": "link", "pins": ["U9.5", "C2.2"], "width_mm": 0.25},
    ]
    batch = bind_pattern(bypass, recipes)
    assert batch["mode"] == "batch" and batch["count"] == 2 and "plan" not in batch
    assert batch["results"] == [bind_pattern(bypass, item) for item in recipes]
    assert compare_patterns(batch, batch)["actions"] == ["incomplete", "incomplete"]
    for invalid in ([], recipes * 33):
        with pytest.raises(ValueError):
            bind_pattern(bypass, invalid)
    with pytest.raises(ValueError, match=r"recipes\[1\]"):
        bind_pattern(bypass, [recipes[0], {"kind": "bad"}])


def test_same_device_link_requires_physical_copper():
    b = _board([("U1", 3, "LDO", [("2", "VOUT", 3), ("4", "VOUT", 5), ("3", "VIN", 6)])])
    tie = {"kind": "link", "pins": ["U1.2", "U1.4"]}
    before = bind_pattern(b, tie)["cases"][0]
    assert before["legs"][0]["route_mm"] is None
    assert before["audit_args"] == ["--trunk", "U1.2", "U1.4"]
    for other in ["U1.2", "U1.3"]:
        with pytest.raises(ValueError):
            bind_pattern(b, dict(tie, pins=["U1.2", other]))
    b.traces.append(TraceSegment("VOUT", "F.Cu", (3, 3), (3, 5), 0.25))
    assert bind_pattern(b, tie)["cases"][0]["legs"][0]["route_mm"] == 2.0


def test_usb_two_cases_worst_skew_and_missing_branch():
    b = _board(
        [
            (
                "J7",
                3,
                "USB-C",
                [("A6", "DP", 3), ("A7", "DM", 5), ("B6", "DP", 2), ("B7", "DM", 7)],
            ),
            ("U4", 11, "STM32F103C8T6", [("9", "DP", 3), ("8", "DM", 5)]),
        ]
    )
    b.traces = [
        TraceSegment("DP", "F.Cu", (3, 3), (11, 3), 0.25),
        TraceSegment("DM", "F.Cu", (3, 5), (11, 5), 0.25),
        TraceSegment("DP", "F.Cu", (3, 2), (3, 3), 0.25),
        TraceSegment("DM", "F.Cu", (3, 7), (3, 5), 0.25),
    ]
    recipe = {"kind": "usb2", "part": "J7", "pins": ["U4.9", "U4.8"]}
    assert discover_patterns(b)["matches"][0]["recipe"] == recipe
    out = bind_pattern(b, recipe)
    assert [row["pair"]["skew_mm"] for row in out["cases"]] == [0, 1]
    assert out["all_trunks_measured"] and out["worst_skew_mm"] == 1
    changed = deepcopy(out)
    changed["cases"][1]["metrics"].update(skew_mm=0.1, longest_stub_mm=15)
    assert compare_patterns(out, changed)["action"] == "tradeoff"
    changed["cases"][0]["metrics"]["skew_mm"] = None
    assert compare_patterns(out, changed)["action"] == "lost_coverage"
    changed["cases"][0]["links"].reverse()
    with pytest.raises(ValueError, match="endpoints"):
        compare_patterns(out, changed)
    assert out["cases"][1]["audit_args"][-6:] == [
        "--trunk",
        "J7.B6",
        "U4.9",
        "--trunk",
        "J7.B7",
        "U4.8",
    ]
    # A non-standard footprint must use the verified explicit contact map.
    b.pads[:4] = [replace(p, pin=str(i)) for i, p in enumerate(b.pads[:4], 1)]
    with pytest.raises(ValueError):
        bind_pattern(b, recipe)
    recipe["contacts"] = ["J7.1", "J7.2", "J7.3", "J7.4"]
    assert bind_pattern(b, recipe)["worst_skew_mm"] == 1
    b.traces.pop()
    partial = bind_pattern(b, recipe)
    assert not partial["all_trunks_measured"] and partial["worst_skew_mm"] is None
    with pytest.raises(ValueError):
        bind_pattern(b, dict(recipe, contacts=["J7.1", "J7.2", "J7.4", "J7.3"]))
    with pytest.raises(ValueError):
        bind_pattern(b, dict(recipe, contacts=["J7.1", "J7.2"] * 2))


def test_series_no_short_and_dedicated_sense_and_clock_branches():
    board = _board(
        [
            ("U1", 3, "STM32F103C8T6", [("5", "S1", 3), ("4", "S2", 5)]),
            ("R7", 7, "100R", [("1", "S1", 3), ("2", "S2", 5)]),
            ("X7", 10, "Crystal 8MHz", [("1", "S1", 3), ("2", "S2", 5)]),
        ]
    )
    for kind, part in [("series", "R7"), ("kelvin", "R7"), ("crystal", "X7")]:
        args = dict(kind=kind, part=part, pins=["U1.5", "U1.4"])
        out = bind_pattern(board, args)
        assert out["cases"][0]["nets"] == ["S1", "S2"]
        assert "preview" not in out
        if kind != "series":
            with pytest.raises(ValueError):
                bind_pattern(board, dict(args, width_mm=0.25))
    with pytest.raises(ValueError):
        bind_pattern(board, dict(kind="link", pins=["U1.5", "R7.2"]))
    power = dict(kind="power-loop", pins=["U1.5", "R7.1", "R7.2", "U1.4"])
    assert bind_pattern(board, power)["cases"][0]["loop"]["status"] == "unchecked"
    with pytest.raises(ValueError):
        bind_pattern(board, dict(power, pins=["U1.5", "R7.1", "X7.2", "U1.4"]))
    diff = dict(kind="differential", pins=["U1.5", "R7.1", "U1.4", "R7.2"])
    assert bind_pattern(board, diff)["worst_skew_mm"] is None
    with pytest.raises(ValueError):
        bind_pattern(board, dict(diff, reference="S1"))


@pytest.mark.parametrize(
    "bad",
    [
        {"part": "U9"},
        {"pins": ["U9.4", "U9.5"]},
        {"pins": ["U9.5"]},
        {"width_mm": True},
        {"clearance_mm": 0.1},
        {"kind": "magic"},
        {"unknown": 0},
    ],
)
def test_reject_invalid_bindings(bypass, bad):
    recipe = dict(kind="bypass", part="C2", pins=["U9.5", "U9.4"])
    with pytest.raises(ValueError):
        bind_pattern(bypass, {**recipe, **bad})
    bypass.components[1] = replace(bypass.components[1], dnp=True)
    with pytest.raises(ValueError):
        bind_pattern(bypass, recipe)


@pytest.mark.integration
@pytest.mark.anyio
async def test_public_board_preview_to_new_copy_and_dynamic_mcp(tmp_path, capsys):
    demo = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    source = tmp_path / "source.epro2"
    with zipfile.ZipFile(demo) as z, zipfile.ZipFile(source, "x") as out:
        for file in z.infolist():
            data = z.read(file)
            if file.filename.endswith(".epru"):
                data = data.replace(b'"x":400,"y":200', b'"x":200,"y":400')
            out.writestr(file, data)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    recipe = tmp_path / "link.json"
    recipe.write_text(
        json.dumps(dict(kind="link", pins=["L1.1", "C1.1"], width_mm=0.25)), encoding="utf-8"
    )
    assert main(["board", "patterns", str(source), "--recipe", str(recipe)]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["source_sha256"] == digest
    assert preview["plan"]["source_sha256"] == digest
    assert len(preview["plan"]["lines"]) == 1
    full = tmp_path / "preview.json"
    full.write_text(json.dumps(preview), encoding="utf-8")
    checked = tmp_path / "recomputed.epro2"
    assert main(["board", "layout-copy", str(source), "--plan", str(full), "-o", str(checked)]) == 0
    assert json.loads(capsys.readouterr().out)["recipe_replayed"] is True
    from eprjphys.services.layout_tools import layout_copy

    for issue in ["plan", "preview", "recipe", "sha256"]:
        bad = deepcopy(preview)
        if issue == "recipe":
            bad["recipe"]["width_mm"] += 0.1
        elif issue == "sha256":
            bad["source_sha256"] = "0" * 64
        else:
            bad[issue]["lines"][0]["points_mm"][0][0] += 1
        target = tmp_path / f"reject-{issue}.epro2"
        full.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError):
            layout_copy(source, full, target)
        assert not target.exists()
    async with open_mcp_session(dynamic_toolsets=True) as (client, _):
        r = await client.call_tool(
            "eprjphys_kit_read",
            {
                "name": "eprjphys_board_patterns",
                "arguments": {"board_path": str(source), "recipe_path": str(recipe)},
            },
        )
        assert not r.is_error, r.content
        assert r.structured_content["plan"] == preview["plan"]
    plan = tmp_path / "lines.json"
    plan.write_text(json.dumps(preview["plan"]), encoding="utf-8")
    dest = tmp_path / "candidate.epro2"
    assert main(["board", "layout-copy", str(source), "--plan", str(plan), "-o", str(dest)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["lines"] == 1
    assert checked.read_bytes() == dest.read_bytes()
    assert main(["board", "patterns", str(dest), "--recipe", str(recipe)]) == 0
    after = json.loads(capsys.readouterr().out)
    assert "plan" not in after and after["preview"]["status"] == "already_connected"
    assert after["cases"][0]["legs"][0]["route_mm"] == pytest.approx(5.08)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


def test_shared_pad_label_does_not_imply_a_battery_or_component_transfer():
    board = _board(
        [
            ("Q1", 3, "MOSFET", [("1", "BAT+", 3), ("2", "CS", 5)]),
            ("R7", 7, "100R", [("1", "CS", 3), ("2", "GND", 5)]),
            ("U1", 8, "Sensor", [("1", "GND", 5), ("2", "CS", 3)]),
        ]
    )
    board.pads.extend(
        [Pad("PAD", "1", "BAT+", "F.Cu", 2, 3, 1, 1), Pad("PAD", "3", "GND", "F.Cu", 11, 5, 1, 1)]
    )
    pins = ["PAD.1", "Q1.1", "Q1.2", "R7.1", "R7.2", "PAD.3"]
    case = bind_pattern(board, dict(kind="power-path", pins=pins))["cases"][0]
    assert len(case["legs"]) == 3 and "loop" not in case
    assert bind_pattern(board, dict(kind="link", pins=pins[:2]))["kind"] == "link"
    with pytest.raises(ValueError):
        bind_pattern(board, dict(kind="power-loop", pins=pins))
    with pytest.raises(ValueError):
        bind_pattern(board, dict(kind="power-path", pins=pins[:3] + ["U1.2", *pins[4:]]))
    binding = dict(part="R7", pins=["PAD.3", "Q1.2"])
    assert bind_pattern(board, dict(kind="sense-filter", **binding))["kind"] == "sense-filter"
    with pytest.raises(ValueError, match="sense-filter"):
        bind_pattern(board, dict(kind="series", **binding))
    pickup = bind_pattern(board, dict(kind="kelvin", part="R7", pins=["U1.2", "U1.1"]))["cases"][0][
        "pickup"
    ]
    assert pickup["status"] == "unchecked"
    assert not pickup["independent_pickup_verified"] and pickup["skew_mm"] is None
    assert pickup["positive"]["segments"][0]["start"] == "U1.2"
    assert pickup["negative"]["segments"][0]["start"] == "U1.1"
