"""Compare a planned transform to actual saved positions, without altering the latter."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from mcp.types import TextContent

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.cli.main import main
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.mcp import project_cache
from eprjphys.mcp.compact_views import compact_probe
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.solvers.board_neighborhood import board_neighborhood, compare_geometry
from eprjphys.solvers.placement_geometry import motions
from eprjphys.solvers.placement_scene import NeighborhoodIndex
from eprjphys.solvers.pose_check import check_poses
from test_pad_probes import BOTTOM, pair, scene
from test_pcb_gates import _multiboard


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    project_cache.clear_projects()
    yield
    project_cache.clear_projects()
    reset_default_tracker()


def _call(
    client: McpSyncTestClient,
    tool: str,
    *,
    resolve_spill: bool = True,
    **args,
):
    res = client.call_tool("eprjphys_" + tool, args)
    assert not res.is_error, parse_call_tool_dict(res)
    block = next(b for b in res.content if isinstance(b, TextContent))
    text = block.text
    data = parse_call_tool_dict(res)
    assert json.loads(text) == data
    if (
        resolve_spill
        and data.get("truncated") is True
        and isinstance(data.get("artifact_uri"), str)
    ):
        return client.read_resource_json(data["artifact_uri"]), text
    return data, text


def _check(a, b, moves, pairs=None):
    before, after = NeighborhoodIndex(a), NeighborhoodIndex(b)
    plan = motions(before, moves)
    states = [board_neighborhood(idx, refs=list(plan), pairs=pairs) for idx in [before, after]]
    result = compare_geometry(*states)
    return check_poses(before, after, plan, result)


@pytest.mark.parametrize("part", [0, 4])
def test_absolute_angle_is_measured_in_board_frame_on_both_faces(part):
    board = scene()
    ref = board.components[part].refdes
    board.components[part] = replace(board.components[part], angle_deg=90)
    board.pads[part] = replace(board.pads[part], y_mm=2.5)
    targets = [
        dict(pose_mil=[-100, 200, -90]),
        dict(pose_mm=[-2.54, 5.08, 270]),
        dict(dx_mm=-4.54, dy_mm=3.08, rotate_deg=180),
    ]
    for target in targets:
        result = board_neighborhood(board, moves=[dict(refdes=ref, **target)])
        row = result["preview"]["components"][0]
        assert row["xy_mm"] == [-2.54, 5.08]
        assert row["pose_mil"] == [-100, 200, 270]
        assert row["angle_deg"] == 270
        assert row["pads"][0]["xy_mm"] == [-2.54, 4.58]
        assert row["layer"] == board.components[part].layer
    absolute = dict(refdes=ref, pose_mil=[1100, 809.4479, 180])
    result = board_neighborhood(board, moves=[absolute])
    assert result["preview"]["components"][0]["pose_mil"] == absolute["pose_mil"]
    assert result["moves"] == [absolute]


def test_absolute_pose_rejects_conflicting_units_mixed_offsets_and_incomplete_records():
    index = NeighborhoodIndex(scene())
    pose = dict(refdes="A1", pose_mm=[1, 2, 45])
    for key, value in [("about", "C1"), ("dx_mm", 0), ("rotate_deg", 0), ("pose_mil", [1, 2, 45])]:
        with pytest.raises(ValueError, match="absolute"):
            motions(index, [{**pose, key: value}])
    for bad in (None, 2, [1, 2], [1, 2, 3, 4], [1, False, 0], [1, 2, 361], [float("nan"), 2, 3]):
        with pytest.raises(ValueError):
            motions(index, [dict(refdes="A1", pose_mil=bad)])
    with pytest.raises(ValueError, match="Repeated"):
        motions(index, [pose, dict(refdes="A1", dx_mm=1)])


@pytest.mark.integration
def test_absolute_pose_cli_mcp_and_projected_mil_evidence_preserve_order(tmp_path, capsys):
    client = McpSyncTestClient(
        runtime=McpRuntimeContext(profile="pcb-probes", max_inline_chars=512)
    )
    board = _multiboard(tmp_path, "directory")
    args = dict(
        board_path=str(board),
        pcb_index=1,
        moves=[
            dict(refdes="U1", pose_mil=[900, 300, -90]),
            dict(refdes="J1", dx_mm=0, dy_mm=1, rotate_deg=45),
        ],
    )
    raw, _ = _call(client, "board_inspect", **args, response_detail="full")
    spilled, _ = _call(
        client,
        "board_inspect",
        resolve_spill=False,
        **args,
        response_detail="full",
    )
    assert spilled["truncated"] is True
    components = client.read_resource_json(spilled["artifact_uri"] + "/slice/preview/components")[
        "value"
    ]
    columns = ["refdes", "component_id", "pose_mil"]
    rows = [[row[k] for k in columns] for row in components]
    assert rows == [[row[k] for k in columns] for row in raw["preview"]["components"]]
    assert [r[0] for r in rows] == ["U1", "J1"]
    assert rows[0][-1] == [900, 300, 270]
    cli = ["board", "inspect", str(board), "--pcb-index", "1"]
    assert (
        main(
            [
                *cli,
                "--pose-mil",
                "U1",
                "900",
                "300",
                "-90",
                "--move",
                "J1",
                "0",
                "1",
                "45",
                "--full",
            ]
        )
        == 0
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["moves"] == args["moves"]
    assert doc["preview"] == raw["preview"]
    assert main([*cli, "--pose-mm", "U1", "22.86", "7.62", "270", "--full"]) == 0
    row = json.loads(capsys.readouterr().out)["preview"]["components"][0]
    assert row["pose_mil"] == rows[0][-1]


def test_exact_anchor_can_still_leave_a_pad_or_an_unplanned_endpoint_out_of_place():
    a, b = scene(), scene()
    a.pads[0] = replace(a.pads[0], x_mm=2.4)
    about = dict(about="C1", rotate_deg=90, dx_mm=0.5, dy_mm=-1)
    moves = [dict(refdes=ref, **about) for ref in ("A1", "C1")]
    b.components[0] = replace(b.components[0], x_mm=6.5, y_mm=5, angle_deg=90)
    b.pads[0] = replace(b.pads[0], x_mm=6.5, y_mm=5.4)
    b.components[2] = replace(b.components[2], x_mm=2.5, y_mm=5, angle_deg=-270)
    b.pads[2] = replace(b.pads[2], x_mm=2.5, y_mm=5)
    pairs = [pair("A1.1", "C1.1"), pair("A1.1", "B1.1")]
    clean = _check(a, b, moves, pairs)
    counts = clean["summary"]["pose_check"]
    assert counts["requested"] == counts["compared_pads"] == 2
    assert counts["max_abs_angle_error_deg"] == counts["max_pad_error_mm"] == 0
    assert counts["max_anchor_error_mm"] == counts["max_abs_pair_error_mm"] == 0
    assert clean["pose_check"]["parts"][0]["pad_exceptions"] == []
    assert "preview" not in clean

    b.pads[1] = replace(b.pads[1], x_mm=7.5)
    changed = _check(a, b, moves, pairs)
    assert changed["summary"]["pose_check"]["max_pad_error_mm"] == 0
    assert changed["summary"]["pose_check"]["max_abs_pair_error_mm"] > 0
    assert changed["pose_check"]["pairs"][0]["error_mm"] == 0
    b.pads[0] = replace(b.pads[0], y_mm=5.44)
    changed = _check(a, b, moves, pairs)
    part = changed["pose_check"]["parts"][0]
    assert part["anchor_error_mm"] == 0 and part["max_pad_error_mm"] == 0.04
    assert part["pad_exceptions"][0]["dxy_mm"] == [0, 0.04]


def test_readback_identifies_side_footprint_and_network_changes_and_incomplete_coverage():
    a, b = scene(), scene()
    b.components[0] = replace(
        b.components[0], angle_deg=358, layer=BOTTOM, footprint_name="different"
    )
    b.pads[0] = replace(b.pads[0], net="CHG", layer=BOTTOM)
    a.pads.append(replace(a.pads[0], pin="2", x_mm=3))
    b.pads.append(replace(b.pads[0], pin="3", x_mm=3))
    b.pads.append(replace(b.pads[1], x_mm=7))
    result = _check(a, b, [{"refdes": "A1", "rotate_deg": 1}, {"refdes": "B1"}])
    counts = result["summary"]["pose_check"]
    assert counts["layer_changed"] == counts["footprint_changed"] == 1
    assert counts["changed_pad_nets"] == counts["changed_pad_layers"] == 1
    assert counts["parts_without_pad_comparison"] == 1
    assert counts["max_abs_angle_error_deg"] == 3
    assert counts["compared_pads"] == 1 and counts["unresolved_pads"] == 3
    left, right = result["pose_check"]["parts"]
    assert left["angle_error_deg"] == -3
    assert left["pad_exceptions"][0]["after_net"] == "CHG"
    assert left["pad_exceptions"][1]["after"] == "missing"
    assert left["pad_exceptions"][2]["baseline"] == "missing"
    assert right["max_pad_error_mm"] is None
    assert right["pad_exceptions"][0]["after"] == "ambiguous"


@pytest.mark.integration
@pytest.mark.parametrize("detail", ["compact", "changes", "full"])
def test_checked_moves_use_saved_routes_and_do_not_pollute_snapshot_cache(tmp_path, capsys, detail):
    client = McpSyncTestClient(profile="pcb-probes")
    board = _multiboard(tmp_path, "directory")
    path = board / "PCB" / "next.epcb2"
    snapshot = path.read_bytes().replace(
        b'"x":1000,"y":300,"angle":0', b'"x":900,"y":300,"angle":270'
    )
    path.write_bytes(snapshot)
    first = _call(client, "board_inspect", board_path=str(board), pcb_index=1)[0]
    second = _call(client, "board_inspect", board_path=str(board), pcb_index=2)[0]
    common = dict(
        board_ref=first["board_ref"],
        after_board_ref=second["board_ref"],
        pairs=[pair("J1.1", "U1.1")],
        include_routes=True,
    )
    planned = dict(refdes="U1", dx_mm=-2.54, rotate_deg=-90)
    args = dict(**common, moves=[planned])
    result, text = _call(client, "board_inspect", **args, response_detail=detail)
    assert result["board_name"] == "First" and result["after_board_name"] == "Second"
    assert result["board_changed"] and not result["board_modified_on_disk"]
    assert "preview" not in result and result["pose_check"]["basis"] == "after_minus_requested"
    summary = result["summary"]["pose_check"]
    assert summary["max_anchor_error_mm"] == summary["max_abs_angle_error_deg"] == 0
    assert summary["max_pad_error_mm"] == summary["max_abs_pair_error_mm"] == 0
    assert result["delta"]["distance_mm"] == [-2.54]
    for mode, pose in [("pose_mil", [900, 300, 270]), ("pose_mm", [22.86, 7.62, -90])]:
        check, _ = _call(
            client,
            "board_inspect",
            **common,
            moves=[{"refdes": "U1", mode: pose}],
            response_detail=detail,
        )
        assert check == result
    if detail != "full":
        assert len(text.encode()) <= 4096
        assert result["pose_check"]["rows"][0] == ["U1", [0, 0], 0, 0]
    else:
        part_row = result["pose_check"]["parts"][0]
        assert [
            part_row[k] for k in ("refdes", "expected_xy_mm", "after_xy_mm", "dxy_mm")
        ] == ["U1", [22.86, 7.62], [22.86, 7.62], [0, 0]]

    expected = _call(client, "board_inspect", **common, refs=["U1"], response_detail="full")[0]
    assert "pose_check" not in expected and "pose_check" not in expected["summary"]
    changed, _ = _call(
        client,
        "board_inspect",
        **common,
        moves=[dict(planned, dx_mm=-2.29, rotate_deg=180)],
        response_detail="full",
    )
    assert changed["summary"]["pose_check"]["max_anchor_error_mm"] == 0.25
    assert changed["pose_check"]["parts"][0]["angle_error_deg"] == 90
    for key in ("baseline", "after", "delta"):
        assert changed[key] == expected[key]
    for phase in ("baseline", "after"):
        assert changed[phase]["pairs"][0]["copper_path"]["status"] == "found"
    assert project_cache.cache_info()["measurement_misses"] == 2

    flags = {"full": ["--full"], "compact": [], "changes": ["--changes-only"]}
    assert (
        main(
            [
                "board",
                "inspect",
                str(board),
                "--pcb-index",
                "1",
                "--after-board",
                str(board),
                "--after-pcb-index",
                "2",
                "--move",
                "U1",
                "-2.54",
                "0",
                "-90",
                "--pair",
                "J1.1",
                "U1.1",
                "--include-routes",
                *flags[detail],
            ]
        )
        == 0
    )
    raw = json.loads(capsys.readouterr().out)
    assert raw["summary"] == result["summary"]
    assert raw["pose_check"] == result["pose_check"]
    assert path.read_bytes() == snapshot


@pytest.mark.integration
def test_edited_trace_only_is_not_evidence_of_requested_motion(tmp_path):
    client = McpSyncTestClient(profile="pcb-probes")
    project = _multiboard(tmp_path, "directory")
    report, _ = _call(
        client,
        "board_inspect",
        board_path=str(project),
        pcb_index=1,
        after_board_path=str(project),
        after_pcb_index=2,
        moves=[dict(refdes="J1", dx_mm=-1, dy_mm=0.1, rotate_deg=180)],
    )
    assert report["board_changed"]
    assert report["summary"]["pose_check"]["max_abs_angle_error_deg"] == 180
    assert report["pose_check"]["rows"] == [["J1", [1.0, -0.1], 180.0, 1.004988]]
    dc, _ = _call(
        client,
        "power_resistance",
        board_path=str(project),
        pcb_index=1,
        after_board_path=str(project),
        after_pcb_index=2,
        pairs=[pair("J1.1", "U1.1")],
        dx_mm=0.2,
    )
    assert dc["board_name"] == "First" and dc["after_board_name"] == "Second"


def test_large_readback_prioritizes_all_four_endpoints_and_two_requested_parts():
    a, b = scene(), scene()
    moves = [dict(refdes=r, rotate_deg=90) for r in ("A1", "B1")]
    pairs = [
        pair("A1.1", "C1.1"),
        pair("B1.1", "X1.1"),
        pair("A1.1", "B1.1"),
        pair("B1.1", "C1.1"),
    ]
    before, after = NeighborhoodIndex(a), NeighborhoodIndex(b)
    states = [
        board_neighborhood(idx, refs=["A1", "B1"], pairs=pairs, include_routes=True)
        for idx in [before, after]
    ]
    data = check_poses(before, after, motions(before, moves), compare_geometry(*states))
    data.update(
        ok=True,
        board_name="First",
        after_board_name="Second",
        board_modified_on_disk=False,
        board_changed=False,
    )
    original = json.dumps(data)
    for changes in [True, False]:
        body = compact_probe(data, budget=4000, changes_only=changes)
        assert len(json.dumps(body, separators=(",", ":")).encode()) <= 4000
        assert len(body["pose_check"]["rows"]) == 2
        assert len(body["delta"]["distance_mm"]) == 4
        assert len(body["delta"]["copper_path"]) == 4
        if changes:
            assert body["pair_order"] == [[p["from_pad"], p["to_pad"]] for p in pairs]
        else:
            for phase in ("baseline", "after"):
                assert len(body[phase]["pairs"]) == len(pairs)
                for i, row in enumerate(body[phase]["pairs"]):
                    labels = body[body[phase].get("pair_keys", phase)]["pairs"][i]
                    assert [labels[k] for k in pairs[i]] == list(pairs[i].values())
                    assert row["distance_mm"] == data[phase]["pairs"][i]["distance_mm"]
    assert json.dumps(data) == original
