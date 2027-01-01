"""Stable compact replies, spatial and sheet pagination, and read-cache invalidation."""

from __future__ import annotations

import io
import json
import os
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import anyio
import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent

from conftest import McpSyncTestClient, open_mcp_session, parse_call_tool_dict
from eprjphys.cli.main import main
from eprjphys.core.ir import BoardGeometry, Component, Pad
from eprjphys.core.pinout import PinRecord, build_project_pin_netlist, slice_pinout
from eprjphys.core.pinout_index import PinoutIndex
from eprjphys.core.query_index import table_page
from eprjphys.demo import demo_board_path
from eprjphys.mcp import project_cache
from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
)
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.solvers.board_index import BoardIndex
from eprjphys.solvers.pad_probes import PadIndex

PROFILE = "pcb-probes"
DEMO = str(demo_board_path())

_CLIENTS: dict[str, McpSyncTestClient] = {}


def _write_mini_eprj3(board_dir: Path) -> Path:
    """Create a tiny connected 2-layer .eprj3 fixture for PCB query tests."""
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_pad.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")

    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_int","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"mcp_cli_int_board"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":60}|',
        '{"type":"LINE","ticket":71,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        '"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,600,0,600,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,600,650,600,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _write_schematic_and_pcb_epro2(path: Path) -> Path:
    """Write a self-contained `.epro2` containing both schematic sheets and a PCB.

    Includes matching nets on ``R2`` (``+3V3`` / ``I2C1_SDA``), a schematic-vs-PCB
    auto-net mismatch on ``R10`` (``NET_AUTO_R10_2`` vs ``$1N_AUTO_R10``), and
    3 unconnected schematic pins (``R10.1``, ``R11.2``, ``U1.13``).
    """
    from test_schematic_pinout import _build_synthetic_epro2_bytes

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_2p","editVersion":"4.1.126"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"padNumber":"1","centerX":-20,"centerY":0,"width":20,"height":20,"shape":"RECT"}|',
        '{"type":"PAD","ticket":3,"id":"p2"}||{"layerId":1,"padNumber":"2","centerX":20,"centerY":0,"width":20,"height":20,"shape":"RECT"}|',
    ]
    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_syn","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"syn_sch_pcb"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_r2"}||{"layerId":1,"x":200,"y":200,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a_r2_d"}||{"parentId":"c_r2","key":"Designator","value":"R2"}|',
        '{"type":"ATTR","ticket":52,"id":"a_r2_f"}||{"parentId":"c_r2","key":"Footprint","value":"fp_2p"}|',
        '{"type":"PAD_NET","ticket":53,"id":"[\\"PAD_NET\\",\\"c_r2\\",\\"1\\",\\"p1\\"]"}||{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":54,"id":"[\\"PAD_NET\\",\\"c_r2\\",\\"2\\",\\"p2\\"]"}||{"padNet":"I2C1_SDA"}|',
        '{"type":"COMPONENT","ticket":60,"id":"c_r10"}||{"layerId":1,"x":400,"y":200,"angle":0}|',
        '{"type":"ATTR","ticket":61,"id":"a_r10_d"}||{"parentId":"c_r10","key":"Designator","value":"R10"}|',
        '{"type":"ATTR","ticket":62,"id":"a_r10_f"}||{"parentId":"c_r10","key":"Footprint","value":"fp_2p"}|',
        '{"type":"PAD_NET","ticket":63,"id":"[\\"PAD_NET\\",\\"c_r10\\",\\"1\\",\\"p1\\"]"}||{"padNet":""}|',
        '{"type":"PAD_NET","ticket":64,"id":"[\\"PAD_NET\\",\\"c_r10\\",\\"2\\",\\"p2\\"]"}||{"padNet":"$1N_AUTO_R10"}|',
    ]
    path.write_bytes(_build_synthetic_epro2_bytes())
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("FOOTPRINT/fp_2p.efoo2", "\n".join(fp_lines) + "\n")
        archive.writestr("PCB/board.epcb2", "\n".join(pcb_lines) + "\n")
    return path


def _demo_decap_and_mcu_pairs():
    from _demo_board_helpers import (
        component_pads,
        find_decoupling_capacitors,
        find_ground_net,
        find_mcu_component,
        load_demo_board,
    )

    board = load_demo_board()
    gnd = find_ground_net(board)
    cap = find_decoupling_capacitors(board, rail_net="3V3")[0]
    mcu = find_mcu_component(board)
    cap_pads = component_pads(cap.refdes, board)
    mcu_pads = component_pads(mcu.refdes, board)
    cap_gnd = next(p for p in cap_pads if p.net == gnd)
    cap_pwr = next(p for p in cap_pads if p.net != gnd)
    mcu_gnd_pads = [p for p in mcu_pads if p.net == gnd]
    mcu_pwr_pads = [p for p in mcu_pads if p.net == cap_pwr.net]
    assert mcu_gnd_pads and mcu_pwr_pads
    return (
        cap,
        mcu,
        f"{cap.refdes}.{cap_pwr.pin}",
        f"{cap.refdes}.{cap_gnd.pin}",
        f"{mcu.refdes}.{mcu_pwr_pads[0].pin}",
        f"{mcu.refdes}.{mcu_gnd_pads[0].pin}",
        [f"{mcu.refdes}.{p.pin}" for p in mcu_gnd_pads],
    )


def _reset_clients() -> None:
    _CLIENTS.clear()
    project_cache.clear_projects()
    shared_rt = McpRuntimeContext(profile=PROFILE)
    std_rt = McpRuntimeContext(
        profile="standard",
        artifacts=shared_rt.artifacts,
        handles=shared_rt.handles,
        metrics=shared_rt.metrics,
    )
    _CLIENTS[PROFILE] = McpSyncTestClient(runtime=shared_rt)
    _CLIENTS["standard"] = McpSyncTestClient(runtime=std_rt)


def _client(profile: str = PROFILE) -> McpSyncTestClient:
    if profile not in _CLIENTS:
        _reset_clients()
    return _CLIENTS[profile]


@pytest.fixture(autouse=True)
def _use_isolated_home(isolated_home, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(isolated_home / "client.key"))
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(isolated_home))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    _reset_clients()
    yield
    _CLIENTS.clear()
    project_cache.clear_projects()


def call(tool: str, profile: str = PROFILE, *, resolve_spill: bool = True, **args: Any):
    client = _client(profile)
    res = client.call_tool("eprjphys_" + tool, args)
    data = parse_call_tool_dict(res)
    assert not res.is_error, data
    block = next(b for b in res.content if isinstance(b, TextContent))
    text = block.text
    assert json.loads(text) == data
    if (
        resolve_spill
        and data.get("truncated") is True
        and isinstance(data.get("artifact_uri"), str)
    ):
        data = client.read_resource_json(data["artifact_uri"])
    return data, text


def call_error(tool: str, profile: str = PROFILE, **args: Any) -> dict[str, Any]:
    client = _client(profile)
    res = client.call_tool("eprjphys_" + tool, args)
    assert res.is_error
    err = parse_call_tool_dict(res)
    assert err["ok"] is False
    return err


@pytest.mark.integration
def test_stable_minimal_tool_manifest_and_profile_exclusion():
    regular = [
        t.model_dump(by_alias=True, exclude_none=True) for t in _client("standard").list_tools()
    ]
    slim = [t.model_dump(by_alias=True, exclude_none=True) for t in _client(PROFILE).list_tools()]
    tools = {t["name"]: t for t in slim}
    assert set(tools) == {
        "eprjphys_board_inspect",
        "eprjphys_board_pinout",
        "eprjphys_power_resistance",
    }
    assert len(json.dumps(slim)) < len(json.dumps(regular)) * 0.15
    regular_again = [
        t.model_dump(by_alias=True, exclude_none=True) for t in _client("standard").list_tools()
    ]
    slim_again = [
        t.model_dump(by_alias=True, exclude_none=True) for t in _client(PROFILE).list_tools()
    ]
    assert regular == regular_again
    assert slim == slim_again

    templates = {t.uri_template for t in _client(PROFILE).list_resource_templates()}
    assert "eprjphys://artifacts/{artifact_id}" in templates
    assert "eprjphys://artifacts/{artifact_id}/slice/{json_pointer}" in templates

    for tool, args, expected_code in [
        ("board_pinout", dict(board_path=DEMO, out_path="no.json"), "PROFILE_RESTRICTED"),
        ("board_validate", dict(board_path=DEMO), "TOOL_DISABLED_IN_PROFILE"),
        (
            "board_inspect",
            dict(board_path=DEMO, target_client_id="unexpected"),
            "PROFILE_RESTRICTED",
        ),
    ]:
        err = call_error(tool, **args)
        assert err["error_code"] == expected_code


@pytest.mark.integration
def test_long_mcp_session_retires_finished_requests_cleanly():
    count = 128

    async def _exercise() -> int:
        completed = 0
        async with open_mcp_session(profile=PROFILE) as (session, _app):
            for _ in range(count):
                await session.send_ping()
                completed += 1
            tools = (await session.list_tools()).tools
            assert len(tools) == 3
        return completed

    assert anyio.run(_exercise) == count


@pytest.mark.integration
def test_oversized_invalid_arguments_and_failed_lookups_keep_recovery_and_structured_errors():
    huge = '错"误\\🧭' * 400
    for bad in (dict(view=huge), {huge: True}):
        err = call_error("board_inspect", board_path=DEMO, **bad)
        assert err["error_code"] == "INVALID_ARGUMENT"
        assert err["recovery_hints"]

    for tool, args, code in (
        ("board_inspect", dict(board_ref=huge), "HANDLE_NOT_FOUND"),
        ("board_inspect", dict(board_path=DEMO, cursor="bad_cursor"), "INVALID_VALUE"),
        ("board_inspect", dict(board_path=DEMO, refs=[huge]), "INVALID_VALUE"),
    ):
        err = call_error(tool, **args)
        assert err["error_code"] == code and err["ok"] is False
        assert err["recovery_hints"]

    def _leaves(exc: BaseException) -> list[BaseException]:
        if isinstance(exc, BaseExceptionGroup):
            return [leaf for sub in exc.exceptions for leaf in _leaves(sub)]
        return [exc]

    try:
        _client(PROFILE).read_resource_json("eprjphys://artifacts/a_missing_artifact")
    except* MCPError as exc_group:
        assert any("a_missing_artifact" in str(err) for err in _leaves(exc_group))
    else:
        pytest.fail("Expected MCPError for missing artifact resource")


@pytest.mark.integration
def test_invalid_path_is_an_input_failure_without_a_local_prefix(tmp_path):
    err = call_error("board_inspect", board_path=str(tmp_path / "missing.epro2"))
    assert err["error_code"] == "FILE_NOT_FOUND"
    assert str(tmp_path) not in err["message"] and repr(str(tmp_path))[1:-1] not in err["message"]


@pytest.mark.integration
def test_feature_window_cli_and_mcp_match_and_resume_with_cursor(capsys):
    from _demo_board_helpers import find_copper_window

    win = find_copper_window(fraction=0.7)
    bounds = [win["x_min"], win["y_min"], win["x_max"], win["y_max"]]
    args = dict(
        board_path=DEMO,
        kinds=["track", "via"],
        bbox_mm=bounds,
        columns=["kind", "index", "net", "bounds_mm"],
        limit=3,
    )
    first, _ = call("board_inspect", **args)
    assert first["view"] == "features"
    assert set(first["feature_counts"]) == {"track", "via"}
    assert sum(first["feature_counts"].values()) == first["page"]["total"] > 3
    argv = ["board", "inspect", DEMO, "--limit", "3", "--bbox-mm", *map(str, bounds)]
    for name in args["kinds"]:
        argv.extend(["--kind", name])
    for name in args["columns"]:
        argv.extend(["--column", name])
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in first.items() if k not in {"board_ref", "nextCursor"}
    }
    filter_opts = {k: v for k, v in args.items() if k != "board_path"}
    rows = list(first["rows"])
    cursor = first.get("nextCursor")
    while cursor is not None:
        page, raw = call(
            "board_inspect",
            board_ref=first["board_ref"],
            cursor=cursor,
            **filter_opts,
        )
        assert page["feature_counts"] == first["feature_counts"]
        assert page.get("omitted_board_features") == first.get("omitted_board_features")
        assert len(raw.encode()) <= 4096 and page["columns"] == args["columns"]
        rows.extend(page["rows"])
        cursor = page.get("nextCursor")
    full, _ = call("board_inspect", **{**args, "limit": 200, "response_detail": "full"})
    assert [r[:3] for r in rows] == [r[:3] for r in full["rows"]]
    assert len(rows) == first["page"]["total"]


def test_board_inspect_rejects_legacy_page_size_flag_and_config(tmp_path, capsys):
    args = ["board", "inspect", DEMO]
    with pytest.raises(SystemExit) as exc:
        main([*args, "--page-size", "2"])
    assert exc.value.code == 2
    capsys.readouterr()
    config = tmp_path / "inspect.json"
    config.write_text('{"page_size": 2}', encoding="utf-8")
    assert main([*args, "--config", str(config)]) != 0
    captured = capsys.readouterr()
    assert "page_size" in captured.out + captured.err
    config.write_text('{"limit": 2}', encoding="utf-8")
    assert main([*args, "--config", str(config)]) == 0
    assert len(json.loads(capsys.readouterr().out)["rows"]) == 2


@pytest.mark.integration
def test_space_can_summarize_six_kinds_in_one_small_read(capsys):
    from _demo_board_helpers import find_copper_window

    win = find_copper_window(fraction=0.7)
    bounds = [win["x_min"], win["y_min"], win["x_max"], win["y_max"]]
    result, body = call(
        "board_inspect",
        board_path=DEMO,
        bbox_mm=bounds,
        include_feature_counts=True,
        columns=["layer", "coverage_pct"],
    )
    assert result["view"] == "space" and "nextCursor" not in result
    assert len(body.encode()) <= 1536
    assert [row[0] for row in result["rows"]] == ["Top Layer", "Bottom Layer"]
    assert all(0 <= row[1] <= 100 for row in result["rows"])
    assert any(row[1] > 0 for row in result["rows"])
    assert set(result["feature_counts"]) == {"hull", "keepout", "pad", "via", "track", "fill"}
    assert sum(result["feature_counts"].values()) > 0
    argv = [
        "board",
        "inspect",
        DEMO,
        "--view",
        "space",
        "--bbox-mm",
        *map(str, bounds),
        "--include-feature-counts",
        "--column",
        "layer",
        "--column",
        "coverage_pct",
    ]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in result.items() if k != "board_ref"
    }


@pytest.mark.integration
def test_exact_pad_selection_can_combine_parts_and_specific_pins_in_one_page(capsys):
    cap, mcu, cap_pwr, cap_gnd, mcu_pwr, mcu_gnd, _ = _demo_decap_and_mcu_pairs()
    missing_pad = f"{mcu.refdes}.999"
    args = dict(
        board_path=DEMO,
        refs=[cap.refdes],
        pad_names=[mcu_pwr, mcu_gnd, cap_pwr, missing_pad],
    )
    first, _ = call("board_inspect", **args, limit=3)
    assert first["missing_pad_indices"] == [3]
    expected_all = sorted({cap_gnd, cap_pwr, mcu_gnd, mcu_pwr})
    assert first["page"]["next_offset"] == 3 and first["page"]["total"] == 4
    more, _ = call("board_inspect", **args, offset=3)
    assert sorted([r[0] for r in first["rows"]] + [r[0] for r in more["rows"]]) == expected_all
    group, _ = call("board_inspect", **args, view="pads", nets=["GND"])
    assert sorted(r[0] for r in group["rows"]) == sorted([cap_gnd, mcu_gnd])
    argv = ["board", "inspect", DEMO, "--ref", cap.refdes, "--limit", "3"]
    for pad in args["pad_names"]:
        argv.extend(["--pad", pad])
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in first.items() if k not in {"board_ref", "nextCursor"}
    }
    for invalid in (dict(limit=2, page_size=2), dict(view="catalog"), dict(moves=[])):
        err = call_error("board_inspect", **args, **invalid)
        assert err["ok"] is False


def test_ambiguous_and_unresolved_land_records_remain_visible_by_exact_name():
    board = BoardGeometry("dup")
    board.pads = [
        Pad("U1", "2", "A", "Top", 1, 1, 0.4, 0.4),
        Pad("U1", "2", "A", "Top", 2, 1, 0.4, 0.4),
        Pad("U1", "20", "B", "Top", 3, 1, 0.4, 0.4),
        Pad("U1", "21", "B", "Top", 4, 1, 0.4, 0.4, is_placeholder=True),
    ]
    idx = BoardIndex(PadIndex(board))
    out = idx.query(view="pads", pad_names=["U1.2", "U1.21"])
    assert [r[-1] for r in out["rows"]] == ["ambiguous", "ambiguous", "unresolved"]
    assert "missing_pad_indices" not in out
    assert idx.query(view="pads", pad_names=["U1.22"])["missing_pad_indices"] == [0]
    assert "U1.22" not in idx._pad_positions


@pytest.mark.integration
def test_board_reference_accepts_same_relative_path_but_rejects_other_paths(tmp_path, monkeypatch):
    _write_mini_eprj3(tmp_path / "a.eprj3")
    _write_mini_eprj3(tmp_path / "b.eprj3")
    monkeypatch.chdir(tmp_path)
    first, _ = call("board_inspect", board_path="a.eprj3", view="pads")
    again, _ = call(
        "board_inspect", board_path="./a.eprj3", board_ref=first["board_ref"], view="pads"
    )
    assert first == again
    err = call_error(
        "board_inspect",
        board_path="b.eprj3",
        board_ref=first["board_ref"],
        view="pads",
    )
    assert err["error_code"] == "HANDLE_CONFLICT"


def test_tiles_round_trip_on_decimal_edges_and_negative_coordinates():
    points = [-0.3, -0.2, -0.05, 0, 0.1, 0.2, 0.3, 0.4, 0.49999999]
    board = BoardGeometry("grid")
    for i, x in enumerate(points, 1):
        ref = "R" + str(i)
        board.components.append(Component(ref, str(i), "Top Layer", x, -0.3, value="10k"))
        board.pads.append(Pad(ref, "1", "GND", "Top Layer", x, -0.3, 0.05, 0.05))
    board.pads.append(Pad("U1", "1", "GND", "Top Layer", 0.3, -0.3, 0.1, 0.1, is_placeholder=True))
    idx = BoardIndex(PadIndex(board))
    tiles = idx.query(view="tiles", tile_mm=0.1)
    visited = []
    for x, y, u, v, n in tiles["rows"]:
        for view in ("catalog", "pads"):
            rows = idx.query(view=view, bbox_mm=[x, y, u, v], nets=["GND"], layer="top layer")[
                "rows"
            ]
            assert n == len(rows)
            if view == "catalog":
                visited.extend(r[0] for r in rows)
    assert visited == [p.refdes for p in board.components]
    assert idx.query(view="pads", refs=["U1"])["rows"][0][3:8] == [None] * 5
    assert idx.query(view="nets")["rows"] == [["GND", 10, 10, 1]]
    for opts in [
        dict(page_size=0),
        dict(layer=""),
        dict(offset=-1),
        dict(bbox_mm=[1, 0, 1, 3]),
        dict(bbox_mm=[0, 0, 1]),
        dict(tile_mm=1),
    ]:
        with pytest.raises(ValueError):
            idx.query(**opts)


def test_cached_board_aggregates_are_isolated_from_filters_and_returned_rows(monkeypatch):
    import eprjphys.solvers.board_index as module

    board = BoardGeometry("aggregate")
    for i in range(4):
        ref = f"R{i}"
        board.components.append(Component(ref, ref, "Top", i, 0))
        board.pads.append(Pad(ref, "1", "N" + str(i // 2), "Top", i, 0, 0.3, 0.3))
    index = BoardIndex(PadIndex(board))
    tile = module._tile
    calls = []

    def count(*args):
        calls.append(1)
        return tile(*args)

    monkeypatch.setattr(module, "_tile", count)
    first = index.query(view="tiles", tile_mm=1, page_size=1)
    first["rows"][0][-1] = 100
    assert index.query(view="tiles", tile_mm=1, offset=1)["page"]["returned"] == 3
    assert index.query(view="tiles", tile_mm=1)["rows"][0][-1] == 1
    assert len(calls) == 8
    assert index.query(view="tiles", tile_mm=1, refs=["R0"])["page"]["total"] == 1
    assert len(index.query(view="tiles", tile_mm=1)["rows"]) == 4
    assert len(index.query(view="tiles", tile_mm=2)["rows"]) == 2
    first = index.query(view="nets", page_size=1)
    first["rows"][0][0] = "mutated"
    assert index.query(view="nets", offset=1)["rows"] == [["N1", 2, 2, 0]]
    window = index.query(view="nets", bbox_mm=[0, -1, 1, 1])
    assert window["rows"] == [["N0", 1, 1, 0]]
    assert index.query(view="nets")["rows"] == [["N0", 2, 2, 0], ["N1", 2, 2, 0]]


def test_compact_page_cursor_honors_byte_cap_even_for_a_single_extreme_row():
    data = ["超长" * 6000, "A", "B", "C"]

    def page(start=0, full=False):
        return table_page("pins", "name", len(data), lambda i: [data[i]], offset=start, full=full)

    first = page()
    assert first["page"]["clipped_text"] and first["page"]["next_offset"] == 1
    assert len(json.dumps(first)) < 1000
    tail = page(1)
    assert tail["page"]["next_offset"] is None
    assert tail["rows"] == [["A"], ["B"], ["C"]]
    assert page(full=True)["rows"][0][0] == data[0]


def test_pin_directory_budget_includes_csv_only_fields_and_tiny_projects():
    pins = [
        PinRecord("J1", "1", "测试" * 5000, net="A", footprint="形状" * 5000),
        PinRecord("J1", "2", "ok", net="B", footprint="F"),
    ]
    idx = PinoutIndex(build_project_pin_netlist(pins, project_name="p", source_kind="test"))
    compact = idx.query()
    assert compact["page"]["next_offset"] == 1 and compact["page"]["clipped_text"]
    csv_out = idx.query(fmt="csv")
    assert csv_out["page"]["clipped_text"] and csv_out["page"]["next_offset"] == 1
    assert len(csv_out["csv"].encode()) < 1000
    assert idx.query(fmt="csv", offset=1)["csv"] == idx.netlist.to_csv(pins=[idx.pins[1]])
    assert idx.query(fmt="csv", full=True)["csv"] == idx.netlist.to_csv()
    with pytest.raises(ValueError):
        idx.query(offset=-1)


def test_csv_budget_counts_escaping_and_recovers_a_wide_first_cell():
    import csv

    name = '"' * 1450
    pins = [PinRecord("U1", "1", name, net="GND")]
    pins += [PinRecord("U1", str(i), '"' * 160, net="GND") for i in range(2, 20)]
    idx = PinoutIndex(build_project_pin_netlist(pins, project_name="p", source_kind="test"))
    offset = 0
    collected = []
    while True:
        out = idx.query(fmt="csv", offset=offset, limit=20)
        assert len(json.dumps(out, ensure_ascii=False).encode()) <= 4096
        rows = list(csv.reader(io.StringIO(out["csv"])))[1:]
        page = out["page"]
        assert rows and page["returned"] == len(rows)
        if offset == 0:
            assert page["clipped_text"] and page["next_offset"] == 1
            raw = idx.query(fmt="csv", offset=0, limit=1, full=True)
            rows = list(csv.reader(io.StringIO(raw["csv"])))[1:]
            assert rows[0][3] == name
        collected += rows
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
        assert offset == len(collected)
    assert collected == list(csv.reader(io.StringIO(idx.netlist.to_csv())))[1:]


@pytest.mark.integration
def test_long_title_keeps_directory_and_measurements_available(tmp_path, capsys):
    d = _multiboard(tmp_path, "directory")
    pcb = d / "PCB" / "board.epcb2"
    title = "附件" * 3300 + " - Rev D"
    pcb.write_bytes(pcb.read_bytes().replace(b"First", title.encode()))
    options = dict(board_path=str(d), pcb_index=1)
    for tool, view, field in [
        ("board_inspect", "catalog", "board_name"),
        ("board_inspect", "pads", "board_name"),
        ("board_pinout", "pins", "project_digest.project_name"),
    ]:
        data, text = call(tool, **options, view=view, limit=1)
        assert len(text.encode()) <= 4096
        assert field in data["clipped_fields"] and data["page"]["next_offset"] == 1
        assert "Rev D" in text and title not in text
        cursor = data["nextCursor"]
        tail, _ = call(
            tool,
            board_ref=data["board_ref"],
            view=view,
            limit=1,
            cursor=cursor,
        )
        assert tail["page"]["next_offset"] is None and tail["rows"] != data["rows"]
        full, _ = call(
            tool,
            board_ref=data["board_ref"],
            view=view,
            limit=1,
            offset=0,
            response_detail="full",
        )
        assert full["rows"] == data["rows"] and "clipped_fields" not in full
        assert full.get("board_name", full.get("project_digest", {}).get("project_name")) == title
    result, text = call("board_inspect", **options, refs=["U1"])
    assert len(text.encode()) <= 4096 and result["clipped_fields"] == ["board_name"]
    assert result["baseline"]["components"][0]["refdes"] == "U1"
    saved, _ = call(
        "board_inspect", board_ref=result["board_ref"], refs=["U1"], response_detail="full"
    )
    assert saved["board_name"] == title
    assert (
        main(
            [
                "board",
                "pinout",
                str(d),
                "--pcb-index",
                "1",
                "--view",
                "pins",
                "--limit",
                "1",
                "--format",
                "csv",
            ]
        )
        == 0
    )
    got = capsys.readouterr()
    assert "--offset 1" in got.err and len(got.out.rstrip().splitlines()) == 2


def test_large_net_page_intersection_and_bounded_cursor_coverage():
    rows = [
        PinRecord(
            "U" + str(i // 100 + 1),
            str(i % 100 + 1),
            "电源焊盘" + "物" * 35,
            net="VCC" if i % 7 else "",
            page_title="Sheet " + str(i // 300 + 1),
        )
        for i in range(3000)
    ]
    netlist = build_project_pin_netlist(
        rows,
        project_name="dense",
        source_kind="fixture",
        pages=sorted({p.page_title for p in rows}),
    )
    idx = PinoutIndex(netlist)
    assert idx.query()["view"] == "pages"
    filters = dict(nets=["vcc"], pages=["Sheet 2"], designators=["u5", "u6"])
    target = [(p.designator, p.pin_number) for p in rows[400:600] if p.net]
    collected = []
    offset = 0
    while offset is not None:
        out = idx.query(view="pins", limit=2000, offset=offset, **filters)
        assert len(json.dumps(out, ensure_ascii=False).encode()) < 4300
        assert "content_hash" not in out["project_digest"] and "pages" not in out["project_digest"]
        assert all(r[5] == "Sheet 2" and r[3] == "VCC" for r in out["rows"])
        collected.extend((r[0], r[1]) for r in out["rows"])
        assert out["page"]["total"] == len(target)
        offset = out["page"]["next_offset"]
    assert collected == target
    assert idx.query(view="parts", search="U5.20", pages=["Sheet 2"])["rows"][0][0] == "U5"
    assert idx.query(view="pins", search="no-such-pin")["rows"] == []
    assert idx.query(view="nets", **filters)["rows"][0][2] == len(target)
    obj = slice_pinout(netlist, limit=1, **filters)
    assert len(obj["nets"]) == len(obj["nets"][0]["endpoints"]) == 1
    assert obj["nets"][0]["omitted"] > 2000
    assert obj["unconnected_pins"] == []
    assert idx.query(view="pins", fmt="csv", offset=9000)["csv"].count("\n") == 1


@pytest.mark.integration
def test_pinout_without_export_and_readable_names_use_one_parse(monkeypatch, capsys):
    from _demo_board_helpers import find_decoupling_capacitors

    cap = find_decoupling_capacitors()[0]
    load = project_cache.extract_project_pinout
    loads = []

    def count(*args, **kwargs):
        loads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(project_cache, "extract_project_pinout", count)
    pin, raw = call("board_pinout", board_path=DEMO, nets=["GND"], limit=1)
    assert pin["view"] == "pins" and pin["page"]["returned"] == 1
    assert pin["page"]["total"] > 10 and "endpoints" not in raw
    assert "content_hash" not in raw and "pinout_ref" not in raw
    parts, text = call("board_pinout", board_path=DEMO, view="parts", designators=[cap.refdes])
    assert parts["rows"][0][:2] == [cap.refdes, cap.value]
    assert not re.search("[0-9a-f]{32}", text)
    assert len(loads) == 1 and not list(project_cache.read_project(demo_board_path())._replies)
    assert main(["board", "pinout", DEMO, "--view", "parts", "--designators", cap.refdes]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == {
        k: v for k, v in parts.items() if k != "board_ref"
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("ref", "pin_a", "sheet_net", "pcb_net", "pin_b", "second_net"),
    [
        ("R2", "1", "+3V3", "+3V3", "2", "I2C1_SDA"),
        ("R10", "2", "NET_AUTO_R10_2", "$1N_AUTO_R10", "1", ""),
    ],
)
def test_sheet_pin_rows_expose_physical_nets_for_measurements(
    tmp_path, ref, pin_a, sheet_net, pcb_net, pin_b, second_net, capsys
):
    archive = str(_write_schematic_and_pcb_epro2(tmp_path / "sch_pcb.epro2"))
    opts = dict(board_path=archive, view="pins", designators=[ref])
    result, _ = call("board_pinout", **opts)
    assert result["columns"][3] == "sheet_net" and result["columns"][-1] == "pcb_net"
    if sheet_net != pcb_net:
        assert "eprjphys_board_inspect view=pads" in result["pcb_note"]
    else:
        assert "pcb_note" not in result
    observed = {r[1]: (r[3], r[-1]) for r in result["rows"]}
    assert observed[pin_a] == (sheet_net, pcb_net)
    assert observed[pin_b] == (second_net, second_net)
    pcb, _ = call("board_inspect", board_path=archive, view="pads", refs=[ref])
    assert [r[-1] for r in result["rows"]] == [r[1] for r in pcb["rows"]]
    filtered, _ = call("board_pinout", **opts, nets=[sheet_net], include_unconnected=False)
    assert filtered["net_filter_scope"] == "sheet_net"
    assert [(r[1], r[3], r[-1]) for r in filtered["rows"]] == [(pin_a, sheet_net, pcb_net)]
    sheet, _ = call("board_pinout", **opts, include_pcb_parity=False)
    assert "pcb_note" not in sheet and "pcb_net" not in sheet["columns"]
    assert main(["board", "pinout", archive, "--view", "pins", "--designators", ref]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == {
        k: v for k, v in result.items() if k != "board_ref"
    }


def test_pcb_net_lookup_is_independent_of_sample_cap_and_never_guesses_a_pad(monkeypatch):
    project = project_cache.read_project(demo_board_path())
    board = BoardGeometry("many", components=[Component("U1", "QFP", "Top", 0, 0)])
    for i in range(1, 65):
        board.pads.append(Pad("U1", str(i), f"P{i}", "Top", i, 0, 0.5, 0.5))
    board.pads += [
        Pad("U1", "1", "DUPLICATE", "Top", 1, 1, 0.5, 0.5),
        Pad("U1", "65", "HOLE", "Top", 65, 0, 1, 1, drill_mm=0.3, plated=False),
        Pad("U1", "66", "UNKNOWN", "Top", 66, 0, 1, 1, is_placeholder=True),
    ]
    sheets = build_project_pin_netlist(
        [PinRecord("U1", str(i), net="S", page_title="A") for i in range(1, 68)],
        project_name="many",
        source_kind="jlc_epro2_schematic",
    )
    monkeypatch.setattr(project_cache, "load_board", lambda *args: board)
    monkeypatch.setattr(project_cache, "extract_project_pinout", lambda *a, **kw: sheets)
    index = project.pinout(True)
    assert len(index.netlist.pcb_parity["net_mismatches"]) == 50
    data = index.query(view="pins", full=True, limit=100)
    observed = {p[1]: p[-1] for p in data["rows"]}
    assert observed["64"] == "P64"
    assert all(observed[p] is None for p in ["1", "65", "66", "67"])


@pytest.mark.integration
@pytest.mark.parametrize("first", [False, True])
def test_sheet_queries_share_postings_with_optional_pcb_parity(first, tmp_path, monkeypatch, capsys):
    archive_path = _write_schematic_and_pcb_epro2(tmp_path / "sch_pcb.epro2")
    archive = str(archive_path)
    load = project_cache.load_board
    extract = project_cache.extract_project_pinout
    calls = []

    def board(*a, **kw):
        calls.append("board")
        return load(*a, **kw)

    def sheets(*a, **kw):
        calls.append("sheets")
        return extract(*a, **kw)

    monkeypatch.setattr(project_cache, "load_board", board)
    monkeypatch.setattr(project_cache, "extract_project_pinout", sheets)
    project = project_cache.read_project(archive_path)
    one = project.pinout(first)
    assert calls == (["sheets", "board"] if first else ["sheets"])
    two = project.pinout(not first)
    assert one.keys is two.keys and one.pins is two.pins
    assert calls == ["sheets", "board"]
    assert project.pinout(True).netlist.pcb_parity
    assert project.pinout(False).netlist.pcb_parity is None
    assert main(["board", "pinout", archive, "--view", "pages", "--no-pcb-parity"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert "pcb_parity" not in cli["project_digest"]
    page, _ = call("board_pinout", view="pages", board_path=archive)
    assert page["rows"] == cli["rows"]
    assert page["project_digest"]["pcb_parity"] and calls == ["sheets", "board"]


@pytest.mark.integration
def test_repeated_sheet_titles_and_pin_names_keep_independent_rows(tmp_path, capsys):
    from test_schematic_pinout import _build_synthetic_epro2_bytes

    path = tmp_path / "multi.epro2"
    path.write_bytes(_build_synthetic_epro2_bytes())
    with zipfile.ZipFile(path, "a") as archive:
        page = archive.read("sheet/01_mcu.esch2")
        archive.writestr(
            "sheet/03_mcu.esch2",
            page.replace(b"pg1", b"pg3")
            .replace(b"+3V3", b"+5V")
            .replace(b"STM32G431", b"OTHER")
            .replace(b"LQFP-48", b"LQFP-64"),
        )
    opts = dict(board_path=str(path), include_pcb_parity=False)
    pages, _ = call("board_pinout", view="pages", **opts)
    digest = pages["project_digest"]
    assert digest["pin_scope"] == "per_page"
    assert digest["counts"]["pins"] == digest["canonical_pins"] + 6
    assert {r[0] for r in pages["rows"]} == {"01_MCU [1]", "01_MCU [2]", "02_PERIPH"}
    project = project_cache.read_project(path)
    assert project.pinout(False).netlist.total_pins() == digest["canonical_pins"]
    for i, (net, value, package) in enumerate(
        [("+3V3", "STM32G431", "LQFP-48"), ("+5V", "OTHER", "LQFP-64")], 1
    ):
        title = f"01_MCU [{i}]"
        selected = dict(**opts, pages=[title])
        first, _ = call("board_pinout", view="pins", limit=1, **selected)
        assert first["rows"][0][3] == net and first["rows"][0][5] == title
        parts, _ = call("board_pinout", view="parts", **selected)
        assert parts["rows"][0][:4] == ["U1", value, package, 6]
        assert first["project_digest"] == digest
        assert (
            main(["board", "pinout", str(path), "--view", "pins", "--pages", title, "--limit", "1"])
            == 0
        )
        assert json.loads(capsys.readouterr().out)["rows"] == first["rows"]
    combined, _ = call("board_pinout", view="parts", designators=["U1"], **opts)
    assert combined["rows"][0][1:4] == ["", "", 12]
    assert combined["rows"][0][-1] == 2
    miss, _ = call("board_pinout", view="pins", pages=["01_MCU [1]"], nets=["+5V"], **opts)
    assert miss["page"]["total"] == 0


def test_duplicate_page_labels_do_not_collide_with_literal_titles_or_expose_uuids():
    from eprjphys.adapters.jlc_schematic import _page_labels

    titles = ["IO", "io", "IO [1]", "f" * 32, "Page 4"]
    names = list(_page_labels([{"title": t} for t in titles]))
    assert len(set(n.casefold() for n in names)) == len(titles)
    assert names[2] == "IO [1]" and "f" * 32 not in names


def test_cli_exact_page_argument_keeps_commas(tmp_path, capsys):
    from test_schematic_pinout import _build_synthetic_epro2_bytes

    path = tmp_path / "pages.epro2"
    original = io.BytesIO(_build_synthetic_epro2_bytes())
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(path, "w") as archive:
        for name in source.namelist():
            archive.writestr(name, source.read(name).replace(b"01_MCU", b"MAIN, MCU"))
    assert main(["board", "pinout", str(path), "--view", "pins", "--page", "MAIN, MCU"]) == 0
    page = json.loads(capsys.readouterr().out)
    assert page["page"]["total"] == 6
    assert all(row[5] == "MAIN, MCU" for row in page["rows"])


@pytest.mark.integration
def test_unconnected_pin_directory_filters_before_paging(tmp_path, capsys):
    archive = str(_write_schematic_and_pcb_epro2(tmp_path / "sch_pcb.epro2"))
    options = dict(board_path=archive, view="pins", net_class="unconnected", offset=1, limit=1)
    data, _ = call("board_pinout", **options)
    assert data["page"]["total"] == 3 and data["page"]["next_offset"] == 2
    assert len(data["rows"]) == 1 and data["rows"][0][3:5] == ["", "unconnected"]
    next_cursor = data.pop("nextCursor")
    board_ref = data.pop("board_ref")
    tail, _ = call(
        "board_pinout",
        board_ref=board_ref,
        view="pins",
        net_class="unconnected",
        limit=1,
        cursor=next_cursor,
    )
    assert tail["page"] == {"total": 3, "offset": 2, "returned": 1, "next_offset": None}
    assert tail["rows"] != data["rows"] and tail["rows"][0][3:5] == ["", "unconnected"]
    args = ["--view", "pins", "--net-class", "unconnected", "--offset", "1", "--limit", "1"]
    assert main(["board", "pinout", archive, *args]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == data


@pytest.mark.integration
def test_compact_wire_stability_overlay_and_safe_drill_down(capsys):
    cap, _, cap_pwr, _, mcu_pwr, _, _ = _demo_decap_and_mcu_pairs()
    params = dict(
        moves=[dict(refdes=cap.refdes, dx_mm=0.5)],
        pairs=[dict(from_pad=cap_pwr, to_pad=mcu_pwr)],
    )
    first, t1 = call("board_inspect", board_path=DEMO, **params)
    board_ref = first["board_ref"]
    _, t2 = call("board_inspect", board_ref=board_ref, **params)
    assert t1 == t2 and len(t1.encode()) < 4300
    assert all(
        k not in t1 for k in ("fingerprint", "content_hash", "component_id", "parse_warnings")
    )
    another, t3 = call(
        "board_inspect",
        board_ref=board_ref,
        moves=[dict(refdes=cap.refdes, dx_mm=1)],
        pairs=params["pairs"],
    )
    assert first["baseline"] == another["baseline"]
    assert first["preview"] != another["preview"]
    assert t1.split(',"moves":')[0] == t3.split(',"moves":')[0]
    assert t1.index("board_ref") > t1.index("delta")

    full_trial, _ = call(
        "board_inspect",
        board_ref=board_ref,
        response_detail="full",
        **params,
    )
    rec = _client(PROFILE).runtime.artifacts.put(
        full_trial,
        tool_name="eprjphys_board_inspect",
        board_ref=board_ref,
    )
    uri = rec.resource_uri
    meaning = _client(PROFILE).read_resource_json(f"{uri}/slice/guidance/distance_mm")
    assert meaning["unit"] == "mm"
    assert meaning["basis"] == "pad_centers_xy"
    assert meaning["preferred_direction"] == "lower_for_local_bypass"
    comp0 = _client(PROFILE).read_resource_json(f"{uri}/slice/baseline/components/0")
    assert "pads" in comp0
    pad_xy = _client(PROFILE).read_resource_json(f"{uri}/slice/baseline/components/0/pads/0/xy_mm")
    assert pad_xy["value"] == first["baseline"]["components"][0]["pads"][0][2:]

    assert (
        main(
            [
                "board",
                "inspect",
                DEMO,
                "--move",
                cap.refdes,
                ".5",
                "0",
                "0",
                "--pair",
                cap_pwr,
                mcu_pwr,
            ]
        )
        == 0
    )
    cli = json.loads(capsys.readouterr().out)
    assert cli["baseline"] == first["baseline"] and cli["preview"] == first["preview"]


@pytest.mark.integration
def test_reused_snapshots_return_isolated_values_and_not_just_path_mtime(tmp_path, monkeypatch):
    directory = _write_mini_eprj3(tmp_path / "mini.eprj3")
    load = project_cache.load_board
    loads = []

    def count(*args):
        loads.append(1)
        return load(*args)

    monkeypatch.setattr(project_cache, "load_board", count)
    args = dict(refs=["J1"], response_detail="full")
    initial, _ = call("board_inspect", board_path=str(directory), **args)
    ref = initial["board_ref"]
    initial["baseline"]["components"][0]["pads"][0]["xy_mm"][0] = 99999.0
    again, _ = call("board_inspect", board_ref=ref, **args)
    other, _ = call("board_inspect", board_ref=ref, radius_mm=5, **args)
    for data in [again, other]:
        assert data["baseline"]["components"][0]["pads"][0]["xy_mm"][0] != 99999.0
    assert len(loads) == 1
    pcb = directory / "PCB" / "board.epcb2"
    old = pcb.stat()
    pcb.write_bytes(pcb.read_bytes().replace(b'"width":60', b'"width":80'))
    os.utime(pcb, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert pcb.stat().st_size == old.st_size
    failed = call_error("board_inspect", board_ref=ref)
    assert failed["error_code"] == "HANDLE_CONFLICT"
    changed, _ = call("board_inspect", board_path=str(directory))
    assert changed["board_ref"] != ref and len(loads) == 2


@pytest.mark.integration
def test_footprint_file_change_invalidates_cached_pads_and_handle(tmp_path):
    directory = _write_mini_eprj3(tmp_path / "mini.eprj3")
    opts = dict(view="pads", refs=["J1"], board_path=str(directory))
    initial, _ = call("board_inspect", **opts)
    footprint = directory / "FOOTPRINT" / "fp_pad.efoo2"
    stat = footprint.stat()
    footprint.write_bytes(footprint.read_bytes().replace(b'"width":40', b'"width":60'))
    os.utime(footprint, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    conflict = call_error("board_inspect", board_ref=initial["board_ref"], view="pads")
    assert conflict["error_code"] == "HANDLE_CONFLICT"
    changed, _ = call("board_inspect", **opts)
    assert changed["rows"][0][5] == pytest.approx(initial["rows"][0][5] * 1.5)
    assert changed["board_ref"] != initial["board_ref"]
    expired = call_error("board_inspect", board_ref=initial["board_ref"], view="pads")
    assert expired["error_code"] == "HANDLE_EXPIRED"


@pytest.mark.integration
def test_cli_and_mcp_use_the_same_optional_grid_origin(tmp_path, capsys):
    source = str(_write_mini_eprj3(tmp_path / "one.eprj3"))
    opts = dict(
        board_path=source,
        pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
        dx_mm=0.3,
        check_dx_mm=0.2,
        response_detail="full",
    )
    initial, _ = call("power_resistance", **opts)
    assert initial["conditions"]["grid_origin_mm"] == [0, 0]
    origin = [0.13, -0.17]
    shifted, _ = call("power_resistance", grid_origin_mm=origin, **opts)
    assert shifted["conditions"]["grid_origin_mm"] == origin
    assert (
        main(
            [
                "power",
                "resistance",
                source,
                "--pair",
                "J1.1",
                "U1.1",
                "--dx-mm",
                "0.3",
                "--check-dx-mm",
                "0.2",
                "--grid-origin-mm",
                "0.13",
                "-0.17",
                "--full",
            ]
        )
        == 0
    )
    from_cli = json.loads(capsys.readouterr().out)
    assert from_cli["conditions"] == shifted["conditions"]
    row = shifted["baseline"]["results"][0]
    assert row["grid_lower_mm"] != initial["baseline"]["results"][0]["grid_lower_mm"]
    for key, pitch in ((None, 0.3), ("mesh_check", 0.2)):
        mcp_row = row[key] if key else row
        raw = from_cli["baseline"]["results"][0]
        cli_row = raw[key] if key else raw
        assert mcp_row["resistance_mohm"] == pytest.approx(cli_row["resistance_mohm"])
        for edge, offset in zip(mcp_row["grid_lower_mm"], origin, strict=True):
            turns = (edge - offset) / pitch
            assert turns == pytest.approx(round(turns), abs=1e-12)


@pytest.mark.integration
def test_revision_cache_key_covers_both_boards_mesh_and_currents(tmp_path, monkeypatch):
    import eprjphys.solvers.pad_resistance as dc

    solved = []
    solve = dc._solve

    def count(*args):
        solved.append(1)
        return solve(*args)

    monkeypatch.setattr(dc, "_solve", count)
    before = _write_mini_eprj3(tmp_path / "one.eprj3")
    after = _write_mini_eprj3(tmp_path / "two.eprj3")
    opts = dict(
        board_path=str(before),
        pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
        dx_mm=0.3,
        after_board_path=str(after),
    )
    initial, msg = call("power_resistance", **opts)
    assert len(solved) == 2
    assert not initial["board_changed"] and "fingerprint" not in msg
    assert initial["delta"][0]["resistance_mohm"] == 0
    pcb = after / "PCB" / "board.epcb2"
    pcb.write_bytes(pcb.read_bytes().replace(b'"width":60', b'"width":80'))
    changed, text = call("power_resistance", **opts)
    assert len(solved) == 3  # only the modified revision
    call("power_resistance", response_detail="changes", **opts)
    assert len(solved) == 3  # projections do not change the physics
    assert changed["board_changed"] and "fingerprint" not in text
    assert changed["delta"][0]["resistance_mohm"] < 0
    assert changed["baseline"] == initial["baseline"]
    more, _ = call("power_resistance", current_a=0.02, check_dx_mm=0.2, **opts)
    assert len(solved) == 7
    assert more["summary"]["mesh_check"]["compared"] == 2
    assert more["baseline"]["results"][0]["sink_drops_mv"]["U1.1"] == pytest.approx(
        2 * changed["baseline"]["results"][0]["sink_drops_mv"]["U1.1"]
    )
    low, _ = call("power_resistance", max_grid_cells=50, **opts)
    assert len(solved) == 9
    needed = low["baseline"]["results"][0]["required_grid_cells"]
    assert needed > 50 and low["summary"]["unresolved"] == 2
    low_changes, _ = call("power_resistance", max_grid_cells=50, response_detail="changes", **opts)
    assert len(solved) == 9
    assert low_changes["ports"][0]["baseline"]["required_grid_cells"] == needed
    assert low_changes["delta"] == [None]


def test_concurrent_lookups_parse_once_and_share_board_pins_and_topology(monkeypatch):
    load = project_cache.load_board
    extract = project_cache.extract_project_pinout
    calls = []
    project = project_cache.read_project(demo_board_path())
    ready = Barrier(8)

    def count_board(*args):
        calls.append("board")
        return load(*args)

    def count_pins(*args, **kwargs):
        calls.append("pins")
        return extract(*args, **kwargs)

    monkeypatch.setattr(project_cache, "load_board", count_board)
    monkeypatch.setattr(project_cache, "extract_project_pinout", count_pins)

    def lookup(i):
        ready.wait(timeout=10)
        if i % 2:
            project.pinout()
        else:
            project.directory.query(view="pads", refs=["C18"])
        return id(project.board), id(project.pinout()), id(project.directory)

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert len(set(executor.map(lookup, range(8)))) == 1
    assert project.topology[1] is project.board
    assert sorted(calls) == ["board", "pins"]


def test_artifact_store_isolates_concurrent_readers_and_escapes_rfc6901_keys():
    store = ArtifactResourceStore()
    loads = {"sink_drops_mv": {"U1.8": 0.5, "A/B~0": 1.25}}
    rec = store.put(loads, tool_name="eprjphys_power_resistance")
    aid = rec.artifact_id
    loads["sink_drops_mv"].clear()
    ready = Barrier(8)

    def read(_):
        ready.wait(timeout=10)
        return store.get_slice(aid, "/sink_drops_mv/U1.8")

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(read, range(8))) == [0.5] * 8
    store.get_payload(aid)["sink_drops_mv"].clear()
    assert store.get_slice(aid, "/sink_drops_mv/A~1B~00") == 1.25


def test_artifact_store_capacity_and_pointer_validation():
    now = [1.0]
    store = ArtifactResourceStore(max_total_bytes=65_536, ttl_seconds=60.0, clock=lambda: now[0])
    rec = store.put(
        {
            "before": {"U1.1": 0, "U1.2": None},
            "after": [1, 2],
        }
    )
    aid = rec.artifact_id
    assert store.get_slice(aid, "/before/U1.1") == 0
    assert store.get_slice(aid, "/before/U1.2") is None
    assert store.get_slice(aid, "/after/0") == 1

    for bad_ptr, expected_code in (
        ("/before/absent", "SLICE_NOT_FOUND"),
        ("/after/2", "SLICE_NOT_FOUND"),
        ("/after/-1", "INVALID_ARRAY_INDEX"),
        ("/after/01", "INVALID_ARRAY_INDEX"),
        ("/~9", "INVALID_JSON_POINTER"),
        ("/__proto__", "FORBIDDEN_JSON_POINTER"),
        ("/after/constructor", "FORBIDDEN_JSON_POINTER"),
        ("/before/__class__", "FORBIDDEN_JSON_POINTER"),
    ):
        with pytest.raises(ArtifactSliceError) as exc_info:
            store.get_slice(aid, bad_ptr)
        assert exc_info.value.error_code == expected_code

    with pytest.raises(ValueError):
        store.put("x" * 70_000)

    now[0] += 61.0
    with pytest.raises(ArtifactNotFoundError) as exp_err:
        store.get_slice(aid, "/after/0")
    assert exp_err.value.error_code == "ARTIFACT_NOT_FOUND"


@pytest.mark.integration
def test_array_endpoint_evidence_orders_xy_vs_saved_copper_routing():
    _, _, _, cap_gnd, _, _, mcu_gnd_pads = _demo_decap_and_mcu_pairs()
    target_pads = mcu_gnd_pads[:4]
    assert len(target_pads) >= 2
    pair_args = [dict(from_pad=cap_gnd, to_pad=p) for p in target_pads]
    compact, _ = call("board_inspect", board_path=DEMO, pairs=pair_args, include_routes=True)
    rec = _client(PROFILE).runtime.artifacts.put(
        compact,
        tool_name="eprjphys_board_inspect",
    )
    pairs_slice = _client(PROFILE).read_resource_json(f"{rec.resource_uri}/slice/baseline/pairs")[
        "value"
    ]
    rows = [
        [
            p["to_pad"],
            p["distance_mm"],
            p["copper_path"]["length_mm"],
            p["copper_path"]["layer_changes"],
        ]
        for p in pairs_slice
    ]
    assert len(rows) == len(target_pads)
    assert all(row[2] >= row[1] for row in rows)
    assert min(rows, key=lambda row: row[1])[0] in target_pads
    assert min(rows, key=lambda row: row[2])[0] in target_pads


@pytest.mark.integration
def test_oversized_tool_response_spills_to_artifact_resource_and_slices():
    small_rt = McpRuntimeContext(profile="standard", max_inline_chars=512)
    small_client = McpSyncTestClient(runtime=small_rt)
    spilled = small_client.call_dict(
        "eprjphys_board_topology",
        {"board_path": DEMO, "response_detail": "full"},
        resolve_spill=False,
    )
    assert spilled["truncated"] is True
    uri = spilled["artifact_uri"]
    assert uri.startswith("eprjphys://artifacts/a_")
    full_doc = small_client.read_resource_json(uri)
    assert full_doc["nodes"]
    first_node = small_client.read_resource_json(f"{uri}/slice/nodes/0")
    assert first_node == full_doc["nodes"][0]


@pytest.mark.integration
def test_repeated_trials_can_request_only_aligned_changes(capsys, tmp_path):
    cap, _, cap_pwr, cap_gnd, mcu_pwr, mcu_gnd, _ = _demo_decap_and_mcu_pairs()
    options = dict(
        pairs=[
            dict(from_pad=cap_pwr, to_pad=mcu_pwr),
            dict(from_pad=cap_gnd, to_pad=mcu_gnd),
        ],
        moves=[dict(refdes=cap.refdes, dx_mm=0.5, rotate_deg=90)],
    )
    initial, initial_text = call("board_inspect", board_path=DEMO, **options)
    params = dict(options, response_detail="changes")
    smaller, text = call("board_inspect", board_ref=initial["board_ref"], **params)
    assert smaller["relative_to"] == "saved_board"
    assert "baseline" not in smaller and "preview" not in smaller
    assert len(text) < len(initial_text) * 0.6
    assert smaller["pair_order"] == [[cap_pwr, mcu_pwr], [cap_gnd, mcu_gnd]]
    assert smaller["pair_nets"] == [["3V3", "3V3"], ["GND", "GND"]]
    assert smaller["delta"]["projected_gap_mm"] == pytest.approx(
        [
            b["projected_gap_mm"] - a["projected_gap_mm"]
            for a, b in zip(initial["baseline"]["pairs"], initial["preview"]["pairs"], strict=True)
        ],
        abs=1e-6,
    )
    assert smaller["delta"] == initial["delta"] and smaller["summary"] == initial["summary"]
    config = tmp_path / "options.json"
    config.write_text(json.dumps(options))
    assert main(["board", "inspect", DEMO, "--config", str(config), "--changes-only"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in smaller.items() if k != "board_ref"
    }
    for name, required in (("board_inspect", "moves"), ("power_resistance", "after_board")):
        err = call_error(name, board_path=DEMO, response_detail="changes")
        assert required in err["message"] or any(required in h for h in err["recovery_hints"])


@pytest.mark.integration
def test_change_only_dc_preserves_unresolved_evidence(tmp_path):
    one = _write_mini_eprj3(tmp_path / "one.eprj3")
    two = _write_mini_eprj3(tmp_path / "two.eprj3")
    params = dict(
        board_path=str(one),
        pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
        after_board_path=str(two),
        dx_mm=0.3,
        check_dx_mm=0.2,
    )
    good, _ = call("power_resistance", response_detail="changes", **params)
    assert good["delta"][0]["resistance_mohm"] == 0
    assert good["ports"][0]["sources"] == ["J1.1"]
    assert good["ports"][0]["after_mesh"]["status"] == "solved"
    assert "after" not in good and "baseline" not in good
    pcb = two / "PCB" / "board.epcb2"
    pcb.write_bytes(pcb.read_bytes().replace(b'"endX":1000', b'"endX":600'))
    broken, _ = call("power_resistance", response_detail="changes", **params)
    assert broken["delta"] == [None]
    assert broken["summary"]["unresolved"] == 1
    assert broken["ports"][0]["after"]["reason"]
    assert broken["ports"][0]["after_mesh"]["status"] == "unresolved"


@pytest.mark.integration
def test_compare_saved_geometry_without_conflating_route_ids(tmp_path, capsys):
    one = _write_mini_eprj3(tmp_path / "one.eprj3")
    two = _write_mini_eprj3(tmp_path / "two.eprj3")
    f = two / "PCB/board.epcb2"
    f.write_bytes(f.read_bytes().replace(b'"x":1000', b'"x":1150'))
    args = dict(
        board_path=str(one),
        after_board_path=str(two),
        refs=["U1"],
        pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
        include_routes=True,
    )
    result, msg = call("board_inspect", response_detail="changes", **args)
    assert result["board_changed"] and "fingerprint" not in msg
    assert result["conditions"]["copper_basis"] == "each_saved_board"
    assert result["delta"]["distance_mm"] == [3.81]
    assert result["delta"]["components"][0]["dx_mm"] == 3.81
    assert "lost_contacts" not in result["delta"]
    route = result["delta"]["copper_path"][0]
    assert route["baseline"] == "found" and route["after"] == "unresolved"
    assert route["length_mm"] is None
    command = [
        "board",
        "inspect",
        str(one),
        "--after-board",
        str(two),
        "--pair",
        "J1.1",
        "U1.1",
        "--ref",
        "U1",
        "--include-routes",
        "--changes-only",
    ]
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out)["delta"] == result["delta"]
    planned = dict(refdes="U1", dx_mm=1)
    verified, _ = call("board_inspect", moves=[planned], **args)
    assert verified["delta"] == result["delta"]
    assert verified["summary"]["pose_check"]["max_abs_pair_error_mm"] == 2.81
    assert verified["pose_check"]["rows"][0] == ["U1", [2.81, 0], 0, 2.81]
    invalid = call_error("board_inspect", **dict(args, moves=[planned, planned]))
    assert "Repeated U1" in invalid["message"]
    f.write_bytes(f.read_bytes().replace(b"+3V3", b"+3V2"))
    mismatch = call_error("board_inspect", **args)
    assert "nets have changed" in mismatch["message"]


@pytest.mark.integration
def test_measurement_cache_limits_and_metrics_exclude_project_data(monkeypatch):
    monkeypatch.setattr(project_cache, "_MAX_SAVED_BYTES", 120)
    monkeypatch.setattr(project_cache, "_MAX_REPLY_BYTES", 100)
    snapshot = project_cache.read_project(demo_board_path())
    for n in (1, 1, 2, 3):
        snapshot.measure("trial", dict(idx=n), lambda: {"private_name": "X" * 40})
    snapshot.measure("trial", dict(idx=4), lambda: {"private_name": "X" * 200})
    diag, _ = call("engine_metrics", profile="standard", limit=1)
    stats = diag["project_cache"]
    assert stats["measurement_hits"] == 1 and stats["measurement_misses"] == 4
    assert stats["measurement_evictions"] == 1 and stats["measurement_oversize"] == 1
    assert "private_name" not in json.dumps(stats) and DEMO not in json.dumps(stats)
    project_cache.clear_projects()
    assert project_cache.cache_info()["measurement_hits"] == 0


@pytest.mark.integration
def test_topology_overview_and_pages_share_graph_and_keep_queries_small(capsys):
    def topo(**opts):
        return call("board_topology", profile="standard", board_path=DEMO, **opts)

    overview, msg = topo()
    assert len(msg.encode()) < 4200 and "nodes" not in overview
    assert "devices" in overview["views"] and "paths" in overview["views"]
    full, _ = topo(response_detail="full", from_ref="U1", limit=200)
    page, _ = topo(view="devices", offset=2, limit=3)
    assert page["page"]["total"] == len(full["nodes"])
    assert [r[0] for r in page["rows"]] == [r["refdes"] for r in full["nodes"][2:5]]
    query, text = topo(from_ref="U1")
    assert len(text) < len(msg) and "power_tree" not in query
    assert query["query_paths"][0]["node_chain"][0] == "U1"
    rows = []
    offset = 0
    while offset is not None:
        page, _ = topo(from_ref="U1", view="paths", offset=offset, limit=2)
        rows.extend(page["rows"])
        offset = page["page"]["next_offset"]
    assert [r[1].split(" → ") for r in rows] == [p["node_chain"] for p in full["query_paths"]]
    args = ["--view", "paths", "--from-ref", "U1", "--offset", "2", "--limit", "2"]
    assert main(["board", "topology", DEMO, *args]) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == rows[2:4]


@pytest.mark.integration
def test_kicad_project_selection_motion_and_fixed_ports_share_read_only_scope(tmp_path):
    from test_whatif_and_kicad import KICAD_2LAYER, KICAD_4LAYER

    sources = {
        tmp_path / "a.kicad_pcb": KICAD_2LAYER,
        tmp_path / "b.kicad_pcb": KICAD_4LAYER,
        tmp_path / "b.kicad_pro": "{}",
    }
    for path, text in sources.items():
        path.write_text(text, encoding="utf8")
    directory, _ = call("board_inspect", board_path=str(tmp_path))
    assert [r[:2] for r in directory["rows"]] == [[1, "a"], [2, "b"]]
    motion, _ = call(
        "board_inspect",
        board_path=str(tmp_path),
        pcb_index=1,
        moves=[dict(refdes="R1", rotate_deg=90, dx_mm=1)],
    )
    assert motion["baseline"]["components"][0]["pads"][0][2:] == [10, -6]
    assert motion["preview"]["components"][0]["pads"][0][2:] == [12, -5]
    part, _ = call(
        "board_inspect", board_path=str(tmp_path), pcb_index=2, view="pads", refs=["J2"]
    )
    assert {r[-1] for r in part["rows"]} == {"ok", "nonconductive"}
    ports = [dict(from_pad="J1.1", to_pad="U1.1")]
    args = dict(board_ref=part["board_ref"], pairs=ports)
    saved, _ = call("board_inspect", include_routes=True, **args)
    route = saved["baseline"]["pairs"][0]["copper_path"]
    assert route["status"] == "found" and route["layer_changes"] == 2
    assert route["length_mm"] > 26
    dc, _ = call(
        "power_resistance",
        after_board_path=str(tmp_path / "b.kicad_pro"),
        dx_mm=0.25,
        check_dx_mm=0.2,
        response_detail="changes",
        **args,
    )
    assert dc["board_changed"] is False
    assert dc["summary"]["mesh_check"]["paired_deltas"] == 1
    assert dc["delta"][0]["mesh_check"]["resistance_mohm"] == pytest.approx(0)
    assert dc["delta"][0]["mesh_check"]["resistance_sign_reversed"] is False
    assert all(p.read_text(encoding="utf8") == source for p, source in sources.items())


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["directory", "archive", "epcb", "two_epcb"])
def test_larger_sheet_member_never_masks_the_physical_board(tmp_path, kind):
    source = _write_mini_eprj3(tmp_path / "mini.eprj3")
    board = (source / "PCB/board.epcb2").read_bytes()
    fp = (source / "FOOTPRINT/fp_pad.efoo2").read_bytes()
    sheet = (
        b'{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|\n'
        b'{"type":"META","ticket":2,"id":"META"}||{"title":"main","text":"'
        + b"x" * (len(board) + len(fp))
        + b'"}|\n'
    )
    sheet += fp.replace(b'"width":40', b'"width":90')
    if kind == "directory":
        path = tmp_path / "project.eprj3"
        path.mkdir()
        (path / "sheet.epru").write_bytes(sheet)
        (path / "pcb.epru").write_bytes(board + fp)
    else:
        path = tmp_path / "project.epro2"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("sheet.epru", sheet)
            if kind == "archive":
                z.writestr("pcb.epru", board + fp)
            else:
                z.writestr("fp_pad.efoo2", fp)
                z.writestr("a.epcb2", board)
                if kind == "two_epcb":
                    z.writestr("b.epcb2", board.replace(b"mcp_cli_int_board", b"Other"))
    directory, _ = call("board_inspect", board_path=str(path), view="boards")
    assert directory["page"]["total"] == (2 if kind == "two_epcb" else 1)
    assert directory["rows"][0] == [1, "mcp_cli_int_board", 2, 2]
    pads, _ = call("board_inspect", board_path=str(path), view="pads", pcb_index=1)
    assert [r[0] for r in pads["rows"]] == ["J1.1", "U1.1"]
    assert all(r[5] == pytest.approx(1.016) and r[-1] == "ok" for r in pads["rows"])
    dc, _ = call(
        "power_resistance",
        board_ref=pads["board_ref"],
        pairs=[dict(from_pad="J1.1", to_pad="U1.1")],
        dx_mm=0.2,
    )
    assert dc["summary"]["solved"] == 1


def _multiboard(tmp_path, kind):
    source = _write_mini_eprj3(tmp_path / "set.eprj3")
    original = source / "PCB/board.epcb2"
    footprint = source / "FOOTPRINT/fp_pad.efoo2"
    one = original.read_bytes().replace(b"mcp_cli_int_board", b"First")
    two = one.replace(b"First", b"Second").replace(b"pcb_int", b"pcb_two")
    two = two.replace(b'"width":60', b'"width":80')
    if kind == "directory":
        original.write_bytes(one)
        (source / "PCB/next.epcb2").write_bytes(two)
        return source
    if kind == "stream":
        f = tmp_path / "multi.epru"
        f.write_bytes(one + footprint.read_bytes() + two)
        return f
    archive = tmp_path / "multi.epro2"
    with zipfile.ZipFile(archive, "w") as z:
        if kind == "archive":
            z.writestr("project.epru", one + footprint.read_bytes() + two)
        else:
            z.writestr("missing_sheets/fp.efoo2", footprint.read_bytes())
            z.writestr("PCB/second.epcb2", two)
            z.writestr("PCB/first.epcb2", one)
    return archive


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["directory", "archive", "stream", "members"])
def test_shared_ids_never_mix_geometry_across_pcbs(tmp_path, capsys, kind):
    source = str(_multiboard(tmp_path, kind))
    initial, text = call("board_inspect", board_path=source)
    assert initial["selection_required"] and "board_ref" not in initial
    assert initial["rows"] == [[1, "First", 2, 2], [2, "Second", 2, 2]]
    assert "pcb_int" not in text and "pcb_two" not in text
    single, _ = call("board_inspect", board_path=source, view="boards", search="second")
    assert single["rows"] == [[2, "Second", 2, 2]]
    first, _ = call("board_inspect", board_path=source, pcb_index=1)
    second, _ = call("board_inspect", board_path=source, pcb_index=2)
    ref = first["board_ref"]
    assert ref != second["board_ref"]
    assert first["board_name"] == "First" and second["board_name"] == "Second"
    pins, _ = call("board_pinout", board_ref=ref, view="pins")
    assert pins["project_digest"]["source_kind"] == "selected_pcb"
    assert pins["project_digest"]["pcb_index"] == 1
    assert pins["page"]["total"] == 2
    graph, _ = call("board_topology", profile="standard", board_ref=ref, view="devices")
    assert graph["pcb_index"] == 1 and graph["board_ref"] == ref
    assert graph["source_kind"] == "selected_pcb" and graph["rows"] == []
    with pytest.raises(ValueError, match="pcb_index"):
        _ = project_cache.read_project(Path(source)).topology
    opts = dict(pairs=[dict(from_pad="J1.1", to_pad="U1.1")], dx_mm=0.3)
    trial, _ = call(
        "power_resistance",
        board_ref=ref,
        after_board_path=source,
        after_pcb_index=2,
        response_detail="changes",
        **opts,
    )
    assert trial["pcb_index"] == 1 and trial["after_pcb_index"] == 2
    assert trial["board_changed"] and trial["delta"][0]["resistance_mohm"] < 0
    by_refs, _ = call(
        "power_resistance",
        board_ref=ref,
        after_board_ref=second["board_ref"],
        response_detail="changes",
        **opts,
    )
    assert by_refs == trial
    both, _ = call("power_resistance", board_ref=ref, after_board_ref=second["board_ref"], **opts)
    assert both["delta"] == trial["delta"]
    assert (
        both["baseline"]["results"][0]["resistance_mohm"]
        > both["after"]["results"][0]["resistance_mohm"]
    )
    for tool, args in [
        ("board_inspect", dict(board_path=source, view="space")),
        ("board_inspect", dict(board_path=source, pcb_index=3)),
        ("power_resistance", dict(board_ref=ref, after_board_path=source, **opts)),
        ("power_resistance", dict(board_path=source, **opts)),
    ]:
        err = call_error(tool, **args)
        assert "pcb_index" in err["message"]
    for tool, extra in (("board_validate", {}), ("board_inspect", {"pcb_index": 2})):
        err = call_error(tool, profile="standard", board_ref=ref, **extra)
        assert err["error_code"] == "HANDLE_CONFLICT"
    assert main(["board", "inspect", source, "--pcb-index", "2"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli == {k: v for k, v in second.items() if k != "board_ref"}


@pytest.mark.integration
def test_multi_pcb_topology_uses_only_project_pages_until_selected(tmp_path, monkeypatch, capsys):
    path = _multiboard(tmp_path, "directory")
    fp = path / "FOOTPRINT/fp_pad.efoo2"
    records = fp.read_text(encoding="utf8")
    pad2 = records.splitlines()[1].replace('"p1"', '"p2"').replace('"num":"1"', '"num":"2"')
    fp.write_text(records + pad2.replace('"centerY":0', '"centerY":80') + "\n", encoding="utf8")
    with (path / "PCB/board.epcb2").open("a", encoding="utf8") as pcb:
        for n, component in enumerate(("c_j1", "c_u1"), 91):
            key = json.dumps(["PAD_NET", component, "2", "p2"])
            header = json.dumps(dict(type="PAD_NET", ticket=n, id=key))
            pcb.write(header + '||{"padNet":"GND"}|\n')
    pages = build_project_pin_netlist(
        [
            PinRecord(r, str(i), net=net, page_title="I/O")
            for r in ("U1", "J9")
            for i, net in enumerate(("BUS", "GND"), 1)
        ],
        project_name="project",
        source_kind="jlc_epro2_schematic",
        pages=["I/O"],
    )
    monkeypatch.setattr(project_cache, "extract_project_pinout", lambda *a, **kw: pages)
    graph, board = project_cache.read_project(path).topology
    assert board is None and {n.refdes for n in graph.nodes} == {"U1", "J9"}
    assert all(n.x_mm is None and n.y_mm is None for n in graph.nodes)
    assert main(["board", "topology", str(path), "--view", "devices"]) == 0
    cli = json.loads(capsys.readouterr().out)
    data, _ = call("board_topology", profile="standard", board_path=str(path), view="devices")
    for out in (cli, data):
        assert out["topology_scope"] == "project_pages" and out["pcb_count"] == 2
        assert {r[0] for r in out["rows"]} == {"U1", "J9"}
    chosen, _ = call(
        "board_topology", profile="standard", board_path=str(path), view="devices", pcb_index=1
    )
    assert {r[0] for r in chosen["rows"]} == {"J1", "U1"}
    assert all(r[-1] is not None for r in chosen["rows"])


@pytest.mark.integration
@pytest.mark.parametrize(
    "tool,profile,options",
    [
        ("board_inspect", PROFILE, dict(view="pads", refs=["U1"], limit=2)),
        ("board_inspect", PROFILE, dict(view="catalog", limit=2)),
        ("board_pinout", PROFILE, dict(view="pins", designators=["U1"], limit=2)),
        (
            "board_pinout",
            PROFILE,
            dict(view="pins", designators=["U1"], limit=2, format="csv", include_pcb_parity=False),
        ),
        ("board_topology", "standard", dict(view="devices", limit=2)),
    ],
)
def test_cursors_and_board_handles_allow_parallel_random_access(tool, profile, options):
    first, raw = call(tool, profile=profile, board_path=DEMO, **options)
    board, _ = call("board_inspect", board_path=DEMO, pcb_index=1)
    selected = call(tool, profile=profile, board_path=DEMO, pcb_index=1, **options)
    reused = call(tool, profile=profile, board_ref=board["board_ref"], **options)
    assert selected[1] == reused[1] == raw
    if tool == "board_inspect":
        old = dict(options)
        old["page_size"] = old.pop("limit")
        assert call_error(tool, board_path=DEMO, **old)["error_code"] == "INVALID_ARGUMENT"
    cursor_2 = first["nextCursor"]
    assert cursor_2 and "sha256" not in raw and "content_hash" not in raw
    assert first["page"]["next_offset"] == 2
    bref = first["board_ref"]

    expected = {}
    for offset in (0, 2, 6):
        expected[offset] = call(tool, profile=profile, board_ref=bref, **options, offset=offset)[0]

    resumed_2, _ = call(tool, profile=profile, board_ref=bref, cursor=cursor_2, **options)
    assert resumed_2 == expected[2]

    def read(offset):
        data, text = call(tool, profile=profile, board_ref=bref, offset=offset, **options)
        for name in ("page", "columns", "rows", "csv", "board_ref", "view"):
            assert data.get(name) == expected[offset].get(name)
        return text

    offsets = [6, 0, 2, 6, 2, 0, 0, 6, 2]
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(read, offsets))
    assert len(set(replies)) == 3
    tail, _ = call(
        tool,
        profile=profile,
        board_ref=bref,
        offset=first["page"]["total"] - 1,
        **options,
    )
    assert tail["page"]["returned"] == 1 and "nextCursor" not in tail


@pytest.mark.integration
def test_cursor_rejects_conflicting_offset_or_mismatched_scope_and_stale_sheet_reads(tmp_path):
    from test_schematic_pinout import _build_synthetic_epro2_bytes

    f = tmp_path / "saved.epro2"
    with zipfile.ZipFile(io.BytesIO(_build_synthetic_epro2_bytes())) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}

    def save_sheet(net):
        with zipfile.ZipFile(f, "w", compression=zipfile.ZIP_STORED) as z:
            for name, data in members.items():
                if name == "sheet/01_mcu.esch2":
                    assert b"+3V3" in data
                    data = data.replace(b"+3V3", net)
                z.writestr(zipfile.ZipInfo(name), data)

    save_sheet(b"+3V3")
    first, _ = call(
        "board_pinout", board_path=str(f), view="pins", limit=2, include_pcb_parity=False
    )
    cursor = first["nextCursor"]
    bref = first["board_ref"]

    # Cursor minted for pinout/pins cannot be used on another tool, view, or conflicting offset.
    demo_pinout, _ = call(
        "board_pinout", board_path=DEMO, view="pins", limit=2, include_pcb_parity=False
    )
    assert (
        call_error(
            "board_inspect",
            board_ref=demo_pinout["board_ref"],
            cursor=demo_pinout["nextCursor"],
        )["error_code"]
        == "INVALID_VALUE"
    )
    assert (
        call_error("board_pinout", board_ref=bref, view="parts", cursor=cursor)["error_code"]
        == "INVALID_VALUE"
    )
    assert (
        call_error("board_pinout", board_ref=bref, view="pins", cursor=cursor, offset=5)[
            "error_code"
        ]
        == "INVALID_ARGUMENT"
    )

    resumed, _ = call(
        "board_pinout",
        board_ref=bref,
        view="pins",
        limit=2,
        include_pcb_parity=False,
        cursor=cursor,
    )
    assert resumed["page"]["offset"] == 2

    # A sheet-only change preserving file size and mtime still invalidates the cached board_ref!
    saved = f.stat()
    save_sheet(b"+5V0")
    assert f.stat().st_size == saved.st_size
    os.utime(f, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert (
        call_error("board_pinout", board_ref=bref, view="pins", include_pcb_parity=False)[
            "error_code"
        ]
        == "HANDLE_CONFLICT"
    )
    fresh, _ = call(
        "board_pinout", board_path=str(f), view="pins", nets=["+5V0"], include_pcb_parity=False
    )
    assert fresh["board_ref"] != bref
    assert fresh["rows"] and all(row[3] == "+5V0" for row in fresh["rows"])
    f.unlink()
    assert (
        call_error(
            "board_pinout",
            board_ref=fresh["board_ref"],
            view="pins",
            include_pcb_parity=False,
        )["error_code"]
        == "HANDLE_CONFLICT"
    )
    _reset_clients()
    assert (
        call_error(
            "board_pinout",
            board_ref=fresh["board_ref"],
            view="pins",
            include_pcb_parity=False,
        )["error_code"]
        == "HANDLE_NOT_FOUND"
    )


@pytest.mark.integration
def test_multiboard_cursors_and_scoped_handles_detect_swapped_pcbs(tmp_path):
    source = _multiboard(tmp_path, "directory")
    boards, _ = call("board_inspect", board_path=str(source), view="boards", limit=1)
    second, _ = call(
        "board_inspect",
        board_path=str(source),
        view="boards",
        limit=1,
        cursor=boards["nextCursor"],
    )
    assert second["rows"][0][:2] == [2, "Second"]
    first, _ = call("board_inspect", board_path=str(source), pcb_index=2, view="pads", limit=1)
    other, _ = call("board_inspect", board_path=str(source), pcb_index=1, view="pads", limit=1)
    assert other["board_ref"] != first["board_ref"]
    repeated, _ = call("board_inspect", board_ref=first["board_ref"], view="pads", limit=1)
    assert repeated == first
    more, _ = call(
        "board_inspect",
        board_ref=first["board_ref"],
        view="pads",
        limit=1,
        cursor=first["nextCursor"],
    )
    assert more["board_ref"] == first["board_ref"] and more["pcb_index"] == 2
    assert more["rows"][0][0] == "U1.1"
    assert (
        call_error(
            "board_inspect",
            board_ref=first["board_ref"],
            pcb_index=1,
            view="pads",
            limit=1,
        )["error_code"]
        == "HANDLE_CONFLICT"
    )
    left, right = source / "PCB/board.epcb2", source / "PCB/next.epcb2"
    a, b = left.read_bytes(), right.read_bytes()
    left.write_bytes(b)
    right.write_bytes(a)
    assert (
        call_error("board_inspect", board_ref=first["board_ref"], view="pads")["error_code"]
        == "HANDLE_CONFLICT"
    )


@pytest.mark.integration
@pytest.mark.parametrize("tool", ["board_inspect", "power_resistance"])
@pytest.mark.parametrize("side", [0, 1])
def test_two_saved_board_references_match_paths_and_verify_both_versions(tmp_path, tool, side):
    boards = [_write_mini_eprj3(tmp_path / f"board{i}.eprj3") for i in range(2)]
    paths = [folder / "PCB/board.epcb2" for folder in boards]
    paths[1].write_bytes(paths[1].read_bytes().replace(b'"width":60', b'"width":80'))
    refs = [
        call("board_inspect", board_path=str(path), view="pads")[0]["board_ref"]
        for path in boards
    ]
    args: dict[str, Any] = dict(pairs=[dict(from_pad="J1.1", to_pad="U1.1")])
    if tool == "board_inspect":
        args["include_routes"] = True
    else:
        args.update(dx_mm=0.2, check_dx_mm=0.1)
    known, _ = call(tool, board_path=str(boards[0]), after_board_path=str(boards[1]), **args)
    request = dict(board_ref=refs[0], after_board_ref=refs[1], **args)
    paired, raw = call(tool, **request)
    assert known == paired and paired["board_changed"]
    assert "hash" not in raw
    for constraint in (dict(after_board_path=str(boards[0])), dict(after_pcb_index=1)):
        assert call_error(tool, **request, **constraint)["error_code"] == "HANDLE_CONFLICT"
    patch_ref = _client(PROFILE).runtime.handles.register(
        "fake-patch", prefix="p", payload={"board_path": str(boards[1])}
    )
    assert (
        call_error(tool, **{**request, "after_board_ref": patch_ref})["error_code"]
        == "HANDLE_CONFLICT"
    )
    with_edits = paths[side]
    stat = with_edits.stat()
    original = with_edits.read_bytes()
    with_edits.write_bytes(
        original.replace(b'"width":60', b'"width":70').replace(b'"width":80', b'"width":90')
    )
    os.utime(with_edits, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    err = call_error(tool, **request)
    assert err["error_code"] == "HANDLE_CONFLICT" and err["details"]["handle"] == refs[side]


def test_column_projection_happens_before_clipping_and_guards_the_order():
    data = [["值" * 4000, str(i), i] for i in range(8)]
    opts = ("parts", "name pad k", len(data), data.__getitem__)
    projected = table_page(*opts, projection=["k", "pad"], limit=7)
    assert projected["columns"] == ["k", "pad"]
    assert projected["rows"] == [[i, str(i)] for i in range(7)]
    assert "clipped_text" not in projected["page"] and projected["page"]["next_offset"] == 7
    for invalid in ([], ["unknown"], ["pad", "pad"], ["K"], "name", [{}]):
        with pytest.raises(ValueError, match="name pad k"):
            table_page(*opts, projection=invalid, offset=99)


@pytest.mark.integration
@pytest.mark.parametrize(
    "command,view,selected",
    [
        ("inspect", "catalog", ["x_mm", "refdes"]),
        ("inspect", "nets", ["net", "unresolved"]),
        ("inspect", "pads", ["pad", "status", "net"]),
        ("inspect", "tiles", ["parts", "xmin_mm"]),
        ("inspect", "outline", ["ring", "edge"]),
        ("inspect", "boards", ["name", "pcb_index"]),
        ("pinout", "pins", ["pin", "designator", "net"]),
        ("pinout", "parts", ["designator", "pins"]),
        ("pinout", "pages", ["pins", "page"]),
        ("pinout", "nets", ["net", "parts"]),
        ("topology", "devices", ["model", "refdes"]),
        ("topology", "edges", ["source_ref", "target_ref"]),
    ],
)
def test_cli_and_mcp_project_matching_columns_before_pagination(command, view, selected, capsys):
    args = dict(board_path=DEMO, view=view, limit=2)
    profile = "standard" if command == "topology" else PROFILE
    name = "board_" + command
    reference, _ = call(name, profile=profile, **args)
    indices = [reference["columns"].index(k) for k in selected]
    result, _ = call(name, profile=profile, columns=selected, **args)
    assert result["columns"] == selected
    assert result["rows"] == [[r[k] for k in indices] for r in reference["rows"]]
    if "nextCursor" in result:
        more, _ = call(
            name,
            profile=profile,
            columns=selected,
            cursor=result["nextCursor"],
            **args,
        )
        assert more["columns"] == selected and more["page"]["offset"] == 2
    flags = [x for key in selected for x in ("--column", key)]
    assert main(["board", command, DEMO, "--view", view, "--limit", "2", *flags]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["columns"] == selected and cli["rows"] == result["rows"]


@pytest.mark.integration
def test_columns_preserve_mismatch_notice_and_csv_header_and_block_full_export(tmp_path, capsys):
    archive = str(_write_schematic_and_pcb_epro2(tmp_path / "sch_pcb.epro2"))
    args = dict(board_path=archive, view="pins", designators=["R10"])
    narrow, _ = call("board_pinout", columns=["pin"], **args)
    assert narrow["rows"] == [["1"], ["2"]] and "view=pads" in narrow["pcb_note"]
    csv_res, _ = call("board_pinout", columns=["pin", "designator"], format="csv", **args)
    assert csv_res["csv"] == "pin,designator\n1,R10\n2,R10\n"
    assert (
        main(
            [
                "board",
                "pinout",
                archive,
                "--view",
                "pins",
                "--designators",
                "R10",
                "--format",
                "csv",
                "--column",
                "pin",
                "--column",
                "designator",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == csv_res["csv"]
    output = tmp_path / "export.csv"
    err = call_error(
        "board_pinout",
        profile="standard",
        **{**args, "columns": ["pin"], "out_path": str(output)},
    )
    assert err["ok"] is False and not output.exists()
    bad = call_error("board_pinout", **{**args, "columns": ["gnd"]})
    assert "pcb_net" in bad["message"]


@pytest.mark.integration
def test_document_order_change_invalidates_scoped_handle_even_for_identical_pcbs(tmp_path):
    source = _multiboard(tmp_path, "directory")
    pcb = source / "PCB/board.epcb2"
    other = source / "PCB/next.epcb2"
    other.write_bytes(pcb.read_bytes().replace(b"pcb_int", b"pcb_two"))
    first, _ = call("board_inspect", board_path=str(source), pcb_index=1)
    second, _ = call("board_inspect", board_path=str(source), pcb_index=2)
    assert first["board_ref"] != second["board_ref"]
    one, two = pcb.read_bytes(), other.read_bytes()
    pcb.write_bytes(two)
    other.write_bytes(one)
    err = call_error("board_inspect", board_ref=first["board_ref"])
    assert err["error_code"] == "HANDLE_CONFLICT"
