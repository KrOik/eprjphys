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

import pytest

from eprjphys.cli.main import main
from eprjphys.core.ir import BoardGeometry, Component, Pad
from eprjphys.core.pinout import PinRecord, build_project_pin_netlist, slice_pinout
from eprjphys.core.pinout_index import PinoutIndex
from eprjphys.core.query_index import table_page
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.demo import demo_board_path
from eprjphys.mcp import project_cache, server
from eprjphys.mcp.response_store import ResponseStore
from eprjphys.solvers.board_index import BoardIndex
from eprjphys.solvers.pad_probes import PadIndex
from test_mcp_cli_integration import _write_mini_eprj3

PROFILE = "pcb-probes"
DEMO = str(demo_board_path())


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    # Direct calls and the CLI must run in the same test vault, independently
    # of an installed engine or the order in which other tests create keys.
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "client.key"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    server.reset_runtime_stores()
    yield
    server.reset_runtime_stores()
    reset_default_tracker()


def rpc(method, profile=PROFILE, **params):
    return server.handle_jsonrpc_request(
        dict(jsonrpc="2.0", method=method, id=4, params=params), profile=profile
    )


def call(tool, profile=PROFILE, **args):
    answer = rpc("tools/call", profile=profile, name="eprjphys_" + tool, arguments=args)
    assert "result" in answer, answer
    body = answer["result"]
    text = body["content"][0]["text"]
    data = body["structuredContent"]
    assert not body["isError"], data
    assert json.loads(text) == data
    return data, text


def test_stable_minimal_tool_manifest_and_profile_exclusion():
    regular = rpc("tools/list", profile="standard")
    slim = rpc("tools/list")
    tools = {t["name"]: t for t in slim["result"]["tools"]}
    assert set(tools) == {
        "eprjphys_board_neighborhood",
        "eprjphys_board_pinout",
        "eprjphys_power_resistance",
        "eprjphys_xref_slice",
    }
    assert "out_path" not in tools["eprjphys_board_pinout"]["inputSchema"]["properties"]
    for name in ("board_neighborhood", "power_resistance", "board_pinout"):
        expected = [{"required": ["board_path"]}, {"required": ["board_ref"]}]
        if name != "power_resistance":
            expected.append({"required": ["page_ref", "offset"]})
        assert tools["eprjphys_" + name]["inputSchema"]["anyOf"] == expected
    assert len(json.dumps(slim)) < len(json.dumps(regular)) * 0.15
    assert regular == rpc("tools/list", profile="standard")
    assert slim == rpc("tools/list")
    for tool, args in [
        ("board_pinout", dict(board_path=DEMO, out_path="no.json")),
        ("board_sanity", dict(board_path=DEMO)),
        ("board_neighborhood", dict(board_path=DEMO, target_client_id="unexpected")),
    ]:
        err = rpc("tools/call", name="eprjphys_" + tool, arguments=args)["error"]["data"]
        assert not err["executed"] and err["error_code"] == "PROFILE_RESTRICTED"


@pytest.mark.parametrize("tunnel", [True, False])
def test_long_stdio_session_retires_finished_requests_before_eof(monkeypatch, tunnel):
    from eprjphys.mcp import stdio_framing
    from eprjphys.mcp.stdio_proxy import StdioMcpProxy

    count = 257
    stream = io.BytesIO(
        b"".join(b'{"jsonrpc":"2.0","method":"ping","id":%d}\n' % i for i in range(count))
    )
    output = io.BytesIO()
    wait = stdio_framing.wait
    pending = []

    def observe(jobs, **kwargs):
        pending.append(len(jobs))
        return wait(jobs, **kwargs)

    monkeypatch.setattr(stdio_framing, "wait", observe)
    if tunnel:
        proxy = StdioMcpProxy(max_workers=2)
        monkeypatch.setattr(
            proxy, "handle_line", lambda s: server.handle_jsonrpc_request(json.loads(s))
        )
        assert proxy.serve(stdin=stream, stdout=output) == 0
    else:
        assert (
            server.run_stdio_server(
                stdin=stream, stdout=output, framing="ndjson", profile=PROFILE, max_workers=2
            )
            == 0
        )
    assert max(pending) <= 8 and len(pending) > 1
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert sorted(row["id"] for row in rows) == list(range(count))
    assert all("result" in row for row in rows)


def test_oversized_invalid_arguments_and_failed_lookups_keep_recovery_and_byte_limit():
    huge = '错"误\\🧭' * 2000
    name = "eprjphys_board_neighborhood"
    for bad in (dict(view=huge), {huge: True}):
        reply = rpc("tools/call", name=name, arguments={"board_path": DEMO, **bad})
        assert reply["error"]["code"] == -32602
        data = reply["error"]["data"]
        assert data["error_code"] and data["truncated"] and data["executed"] is False
        assert len(json.dumps(reply, ensure_ascii=False).encode()) <= 4096
    for tool, args, code in (
        (name, dict(board_ref=huge), "HANDLE_NOT_FOUND"),
        (name, dict(page_ref="q_" + huge, offset=0), "HANDLE_NOT_FOUND"),
        (name, dict(board_path=DEMO, refs=[huge]), "INVALID_ARGUMENT"),
        ("eprjphys_xref_slice", dict(result_ref=huge, path="x"), "RESULT_EXPIRED"),
    ):
        result = rpc("tools/call", name=tool, arguments=args)["result"]
        val = result["structuredContent"]
        text = result["content"][0]["text"]
        assert result["isError"] and val["error_code"] == code and val["ok"] is False
        assert val.get("executed") is False and val.get("retry_safe") is False
        assert val["phase"] and val["next_action"] and val["error"].startswith(code)
        assert json.loads(text) == val and len(text.encode()) <= 4096 and huge not in text


def test_invalid_path_is_an_input_failure_without_a_local_prefix(tmp_path):
    for path, code in [
        (tmp_path / "missing.epro2", "FILE_NOT_FOUND"),
        (tmp_path / ("a" * 33000 + ".epro2"), "INVALID_ARGUMENT"),
    ]:
        res = rpc(
            "tools/call", name="eprjphys_board_neighborhood", arguments={"board_path": str(path)}
        )
        val = res["result"]["structuredContent"]
        assert val["error_code"] == code and val["executed"] is False
        assert (
            str(tmp_path) not in val["message"] and repr(str(tmp_path))[1:-1] not in val["message"]
        )


def test_feature_window_cli_and_mcp_match_and_resume_without_repeating_counts(capsys):
    args = dict(
        board_path=DEMO,
        kinds=["track", "via"],
        bbox_mm=[20, 6, 26, 10],
        columns=["kind", "index", "net", "bounds_mm"],
        page_size=3,
    )
    first, _ = call("board_neighborhood", **args)
    assert first["view"] == "features"
    assert set(first["feature_counts"]) == {"track", "via"}
    assert sum(first["feature_counts"].values()) == first["page"]["total"] > 3
    argv = ["board", "neighborhood", DEMO, "--page-size", "3", "--bbox-mm", "20", "6", "26", "10"]
    for name in args["kinds"]:
        argv.extend(["--kind", name])
    for name in args["columns"]:
        argv.extend(["--column", name])
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in first.items() if k not in {"board_ref", "page_ref"}
    }
    rows, offset = list(first["rows"]), first["page"]["next_offset"]
    while offset is not None:
        page, raw = call("board_neighborhood", page_ref=first["page_ref"], offset=offset)
        assert "feature_counts" not in page and "omitted_board_features" not in page
        assert len(raw.encode()) <= 4096 and page["columns"] == args["columns"]
        rows.extend(page["rows"])
        offset = page["page"]["next_offset"]
    full, _ = call("board_neighborhood", **{**args, "page_size": 200, "response_detail": "full"})
    assert [r[:3] for r in rows] == [r[:3] for r in full["rows"]]
    assert len(rows) == first["page"]["total"]


def test_space_can_summarize_six_kinds_in_one_small_read(capsys):
    bounds = [20, 6, 26, 10]
    result, body = call(
        "board_neighborhood",
        board_path=DEMO,
        bbox_mm=bounds,
        include_feature_counts=True,
        columns=["layer", "coverage_pct"],
    )
    assert result["view"] == "space" and "page_ref" not in result
    assert len(body.encode()) <= 1536
    assert result["rows"] == [["Top Layer", 38.8978], ["Bottom Layer", 24.9488]]
    assert result["feature_counts"] == dict(hull=4, keepout=0, pad=18, via=3, track=51, fill=27)
    argv = [
        "board",
        "neighborhood",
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


def test_exact_pad_selection_can_combine_parts_and_specific_pins_in_one_page(capsys):
    args = dict(board_path=DEMO, refs=["C18"], pad_names=["U1.36", "U1.35", "C18.2", "U1.999"])
    first, _ = call("board_neighborhood", **args, limit=3)
    assert first["missing_pad_indices"] == [3]
    assert [r[0] for r in first["rows"]] == ["C18.1", "C18.2", "U1.35"]
    assert first["page"]["next_offset"] == 3 and first["page"]["total"] == 4
    more, _ = call("board_neighborhood", **args, offset=3)
    assert [r[0] for r in more["rows"]] == ["U1.36"]
    group, _ = call("board_neighborhood", **args, view="pads", nets=["GND"])
    assert [r[0] for r in group["rows"]] == ["C18.1", "U1.35"]
    argv = ["board", "neighborhood", DEMO, "--ref", "C18", "--limit", "3"]
    for pad in args["pad_names"]:
        argv.extend(["--pad", pad])
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in first.items() if k not in {"board_ref", "page_ref"}
    }
    for invalid in (dict(limit=2, page_size=2), dict(view="catalog"), dict(moves=[])):
        out = rpc("tools/call", name="eprjphys_board_neighborhood", arguments={**args, **invalid})
        assert out["result"]["isError"]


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


def test_board_reference_accepts_same_relative_path_but_rejects_other_paths(tmp_path, monkeypatch):
    _write_mini_eprj3(tmp_path / "a.eprj3")
    _write_mini_eprj3(tmp_path / "b.eprj3")
    monkeypatch.chdir(tmp_path)
    first, _ = call("board_neighborhood", board_path="a.eprj3", view="pads")
    again, _ = call(
        "board_neighborhood", board_path="./a.eprj3", board_ref=first["board_ref"], view="pads"
    )
    assert first == again
    err = rpc(
        "tools/call",
        name="eprjphys_board_neighborhood",
        arguments=dict(board_path="b.eprj3", board_ref=first["board_ref"], view="pads"),
    )
    assert err["result"]["structuredContent"]["error_code"] == "HANDLE_CONFLICT"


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
    csv = idx.query(fmt="csv")
    assert csv["page"]["clipped_text"] and csv["page"]["next_offset"] == 1
    assert len(csv["csv"].encode()) < 1000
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


def test_long_title_keeps_directory_and_measurements_available(tmp_path, capsys):
    d = _multiboard(tmp_path, "directory")
    pcb = d / "PCB" / "board.epcb2"
    title = "附件" * 3300 + " - Rev D"
    pcb.write_bytes(pcb.read_bytes().replace(b"First", title.encode()))
    options = dict(board_path=str(d), pcb_index=1)
    for tool, view, field in [
        ("board_neighborhood", "catalog", "board_name"),
        ("board_neighborhood", "pads", "board_name"),
        ("board_pinout", "pins", "project_digest.project_name"),
    ]:
        data, text = call(tool, **options, view=view, limit=1)
        assert len(text.encode()) <= 4096
        assert field in data["clipped_fields"] and data["page"]["next_offset"] == 1
        assert "Rev D" in text and title not in text
        token = data["page_ref"]
        tail, _ = call(tool, page_ref=token, offset=1)
        assert tail["page"]["next_offset"] is None and tail["rows"] != data["rows"]
        full, _ = call(tool, page_ref=token, offset=0, response_detail="full")
        assert full["rows"] == data["rows"] and "clipped_fields" not in full
        assert full.get("board_name", full.get("project_digest", {}).get("project_name")) == title
    result, text = call("board_neighborhood", **options, refs=["U1"])
    assert len(text.encode()) <= 4096 and result["clipped_fields"] == ["board_name"]
    assert result["baseline"]["components"][0]["refdes"] == "U1"
    saved, _ = call(
        "board_neighborhood", board_ref=result["board_ref"], refs=["U1"], response_detail="full"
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


def test_pinout_without_export_and_readable_names_use_one_parse(monkeypatch, capsys):
    load = project_cache.extract_project_pinout
    loads = []

    def count(*args, **kwargs):
        loads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(project_cache, "extract_project_pinout", count)
    pin, raw = call("board_pinout", board_path=DEMO, nets=["GND"], limit=1)
    assert pin["view"] == "pins" and pin["page"]["returned"] == 1
    assert pin["page"]["total"] > 15 and "endpoints" not in raw
    assert "content_hash" not in raw and "pinout_ref" not in raw
    parts, text = call("board_pinout", board_path=DEMO, view="parts", designators=["C18"])
    assert parts["rows"][0][:3] == ["C18", "100nF", "0402"]
    assert not re.search("[0-9a-f]{32}", text)
    assert len(loads) == 1 and not list(project_cache.read_project(demo_board_path())._replies)
    assert main(["board", "pinout", DEMO, "--view", "parts", "--designators", "C18"]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == parts


def test_sheet_pin_rows_expose_physical_nets_for_measurements(capsys):
    opts = dict(board_path=DEMO, view="pins", designators=["C18"])
    result, _ = call("board_pinout", **opts)
    assert result["columns"][3] == "sheet_net" and result["columns"][-1] == "pcb_net"
    assert "view=pads" in result["pcb_note"]
    assert [(r[1], r[3], r[-1]) for r in result["rows"]] == [
        ("1", "3V3", "GND"),
        ("2", "GND", "3V3"),
    ]
    pcb, _ = call("board_neighborhood", board_path=DEMO, view="pads", refs=["C18"])
    assert [r[-1] for r in result["rows"]] == [r[1] for r in pcb["rows"]]
    ground, _ = call("board_pinout", **opts, nets=["GND"], include_unconnected=False)
    assert ground["net_filter_scope"] == "sheet_net"
    assert ground["rows"][0][1] == "2" and ground["rows"][0][-1] == "3V3"
    sheet, _ = call("board_pinout", **opts, include_pcb_parity=False)
    assert "pcb_note" not in sheet and "pcb_net" not in sheet["columns"]
    assert main(["board", "pinout", DEMO, "--view", "pins", "--designators", "C18"]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == result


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


@pytest.mark.parametrize("first", [False, True])
def test_sheet_queries_share_postings_with_optional_pcb_parity(first, monkeypatch, capsys):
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
    project = project_cache.read_project(demo_board_path())
    one = project.pinout(first)
    assert calls == (["sheets", "board"] if first else ["sheets"])
    two = project.pinout(not first)
    assert one.keys is two.keys and one.pins is two.pins
    assert calls == ["sheets", "board"]
    assert project.pinout(True).netlist.pcb_parity
    assert project.pinout(False).netlist.pcb_parity is None
    assert main(["board", "pinout", DEMO, "--view", "pages", "--no-pcb-parity"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert "pcb_parity" not in cli["project_digest"]
    page, _ = call("board_pinout", view="pages", board_path=DEMO)
    assert page["rows"] == cli["rows"]
    assert page["project_digest"]["pcb_parity"] and calls == ["sheets", "board"]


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


def test_unconnected_pin_directory_filters_before_paging(capsys):
    options = dict(board_path=DEMO, view="pins", net_class="unconnected", offset=1, limit=1)
    data, _ = call("board_pinout", **options)
    assert data["page"]["total"] == 3 and data["page"]["next_offset"] == 2
    assert len(data["rows"]) == 1 and data["rows"][0][3:5] == ["", "unconnected"]
    tail, _ = call(
        "board_pinout", page_ref=data.pop("page_ref"), offset=data["page"]["next_offset"]
    )
    assert tail["page"] == {"total": 3, "offset": 2, "returned": 1, "next_offset": None}
    assert tail["rows"] != data["rows"] and tail["rows"][0][3:5] == ["", "unconnected"]
    args = ["--view", "pins", "--net-class", "unconnected", "--offset", "1", "--limit", "1"]
    assert main(["board", "pinout", DEMO, *args]) == 0
    assert {"ok": True, **json.loads(capsys.readouterr().out)} == data


def test_compact_wire_stability_overlay_and_safe_drill_down(capsys):
    params = dict(
        moves=[dict(refdes="C18", dx_mm=0.5)], pairs=[dict(from_pad="C18.2", to_pad="U1.36")]
    )
    first, t1 = call("board_neighborhood", board_path=DEMO, **params)
    board_ref = first["board_ref"]
    _, t2 = call("board_neighborhood", board_ref=board_ref, **params)
    assert t1 == t2 and len(t1.encode()) < 4300
    assert all(
        k not in t1 for k in ("fingerprint", "content_hash", "component_id", "parse_warnings")
    )
    another, t3 = call(
        "board_neighborhood",
        board_ref=board_ref,
        moves=[dict(refdes="C18", dx_mm=1)],
        pairs=params["pairs"],
    )
    assert first["baseline"] == another["baseline"]
    assert first["preview"] != another["preview"]
    assert t1.split(',"moves":')[0] == t3.split(',"moves":')[0]
    assert t1.index("board_ref") > t1.index("delta")
    ref = first["result_ref"]
    meaning, _ = call("xref_slice", result_ref=ref, path="guidance.distance_mm")
    assert meaning["value"]["unit"] == "mm"
    assert meaning["value"]["basis"] == "pad_centers_xy"
    assert meaning["value"]["preferred_direction"] == "lower_for_local_bypass"
    children, _ = call("xref_slice", result_ref=ref, directory=True, path="baseline.components[0]")
    assert any(row["path"] == "baseline.components[0].pads" for row in children["directory"])
    item, _ = call("xref_slice", result_ref=ref, path="baseline.components[0].pads[0].xy_mm")
    assert item["value"] == first["baseline"]["components"][0]["pads"][0][2:]
    fields = ["guidance.distance_mm", "baseline.components[0].pads[0].xy_mm"]
    both, _ = call("xref_slice", result_ref=ref, paths=fields)
    assert both["complete"] and list(both["values"]) == fields
    assert list(both["values"].values()) == [meaning["value"], item["value"]]
    assert (
        main(
            [
                "board",
                "neighborhood",
                DEMO,
                "--move",
                "C18",
                ".5",
                "0",
                "0",
                "--pair",
                "C18.2",
                "U1.36",
            ]
        )
        == 0
    )
    cli = json.loads(capsys.readouterr().out)
    assert cli["baseline"] == first["baseline"] and cli["preview"] == first["preview"]


def test_reused_snapshots_return_isolated_values_and_not_just_path_mtime(tmp_path, monkeypatch):
    directory = _write_mini_eprj3(tmp_path / "mini.eprj3")
    load = project_cache.load_board
    loads = []

    def count(*args):
        loads.append(1)
        return load(*args)

    monkeypatch.setattr(project_cache, "load_board", count)
    args = dict(refs=["J1"], response_detail="full")
    initial, _ = call("board_neighborhood", board_path=str(directory), **args)
    ref = initial["board_ref"]
    initial["baseline"]["components"][0]["pads"][0]["xy_mm"][0] = 99999.0
    again, _ = call("board_neighborhood", board_ref=ref, **args)
    other, _ = call("board_neighborhood", board_ref=ref, radius_mm=5, **args)
    for data in [again, other]:
        assert data["baseline"]["components"][0]["pads"][0]["xy_mm"][0] != 99999.0
    assert len(loads) == 1
    pcb = directory / "PCB" / "board.epcb2"
    old = pcb.stat()
    pcb.write_bytes(pcb.read_bytes().replace(b'"width":60', b'"width":80'))
    os.utime(pcb, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert pcb.stat().st_size == old.st_size
    failed = rpc("tools/call", name="eprjphys_board_neighborhood", arguments=dict(board_ref=ref))
    assert failed["result"]["structuredContent"]["error_code"] == "HANDLE_CONFLICT"
    changed, _ = call("board_neighborhood", board_path=str(directory))
    assert changed["board_ref"] != ref and len(loads) == 2


def test_footprint_file_change_invalidates_cached_pads_and_handle(tmp_path):
    directory = _write_mini_eprj3(tmp_path / "mini.eprj3")
    opts = dict(view="pads", refs=["J1"], board_path=str(directory))
    initial, _ = call("board_neighborhood", **opts)
    footprint = directory / "FOOTPRINT" / "fp_pad.efoo2"
    stat = footprint.stat()
    footprint.write_bytes(footprint.read_bytes().replace(b'"width":40', b'"width":60'))
    os.utime(footprint, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    changed, _ = call("board_neighborhood", **opts)
    assert changed["rows"][0][5] == pytest.approx(initial["rows"][0][5] * 1.5)
    assert changed["board_ref"] != initial["board_ref"]
    failed = rpc(
        "tools/call",
        name="eprjphys_board_neighborhood",
        arguments={
            "board_ref": initial["board_ref"],
            "view": "pads",
        },
    )
    assert failed["result"]["structuredContent"]["error_code"] == "HANDLE_CONFLICT"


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


def test_compact_store_only_decodes_on_demand_once_across_concurrent_readers(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.mcp import response_store

    decoded = []

    def unpack(wire):
        decoded.append(len(wire))
        return json.loads(wire)

    monkeypatch.setattr(response_store, "json", SimpleNamespace(dumps=json.dumps, loads=unpack))
    store = ResponseStore()
    loads = {"sink_drops_mv": {"U1.8": 0.5}}
    ref = store.save(loads)
    assert ref is not None and ref == store.save(loads)
    loads["sink_drops_mv"].clear()
    assert not decoded
    ready = Barrier(8)

    def read(_):
        ready.wait(timeout=10)
        return store.read(ref, path='sink_drops_mv["U1.8"]')["value"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(read, range(8))) == [0.5] * 8
    store.read(ref)["value"].clear()
    assert store.read(ref, search="U1.8")["matches"][0]["path"] == 'sink_drops_mv["U1.8"]'
    assert len(decoded) == 1


def test_plain_text_and_structured_results_do_not_alias_or_evict_on_failed_save():
    store = ResponseStore(max_result_chars=100, max_total_chars=64)
    text = '{"pin":"U1.8"}'
    plain = store.save(text)
    structured = store.save(json.loads(text))
    assert plain != structured == store.save_serialized(text)
    assert store.save("x" * 65) is None and store.save_serialized("0" * 65) is None
    assert store.read(plain)["value"] == text
    assert store.read(plain, path="pin")["error_code"] == "RESULT_NOT_JSON"
    assert store.read(structured, path="pin")["value"] == "U1.8"


def test_search_resume_rewind_and_parallel_terms_are_exact_and_bounded(monkeypatch):
    from eprjphys.mcp import response_store

    store = ResponseStore()
    key = store.save({"rows": [f"wire-{i} net-{i % 2}" for i in range(350)]})
    walk = response_store._search_nested
    visits = []

    def track(value, query, prefix=""):
        if not prefix:
            visits.append(query)
        yield from walk(value, query, prefix)

    monkeypatch.setattr(response_store, "_search_nested", track)
    pos, hits = 0, []
    while pos is not None:
        page = store.read(key, search="WIRE" if pos else "wire", offset=pos, limit=24, budget=350)
        assert page["total_matches"] == 350 and page["matches"]
        hits += [match["path"] for match in page["matches"]]
        pos = page["next_offset"]
    assert hits == [f"rows[{i}]" for i in range(350)]
    assert visits == ["wire", "wire"]
    assert store.read(key, search="wire", offset=10**30)["matches"] == []

    # Rewinding or skipping matches, changing the term and shared access never
    # require a user to maintain a private iterator token.
    def read(spec):
        parity, start = spec
        data = store.read(key, search=f"net-{parity}", offset=start, limit=5)
        assert data["total_matches"] == 175
        return [m["path"] for m in data["matches"]]

    cases = [(0, 80), (0, 0), (0, 90), (1, 150), (0, 171), (1, 20)] * 5
    with ThreadPoolExecutor(max_workers=5) as pool:
        output = list(pool.map(read, cases))
    for (parity, start), actual in zip(cases, output, strict=True):
        assert actual == [f"rows[{2 * i + parity}]" for i in range(start, min(175, start + 5))]


def test_exact_fields_share_a_snapshot_and_budget_without_silent_truncation(monkeypatch):
    now = [1.0]
    store = ResponseStore(clock=lambda: now[0], ttl_seconds=60)
    monkeypatch.setattr(server, "_RESPONSE_STORE", store)
    ref = store.save(
        {
            "before": {"U1.1": 0, "U1.2": None},
            "long": "字" * 5000,
            "first": ["数" * 1000],
            "other": ["数" * 1000],
            "after": [1, 2],
        }
    )
    fields = [
        'before["U1.1"]',
        "before['U1.2']",
        "before.absent",
        "long",
        "first",
        "other",
        "after[2]",
        "after[0]",
    ]
    partial, text = call("xref_slice", result_ref=ref, paths=fields)
    assert len(text.encode()) <= 4096
    assert not partial["complete"]
    assert partial["omitted"] == ["long", "other"]
    assert partial["missing"] == ["before.absent", "after[2]"]
    assert list(partial["values"].values()) == [0, None, ["数" * 1000], 1]
    partial["values"]["first"].clear()
    assert store.read(ref, path="first")["value"] == ["数" * 1000]
    for bad in (
        [],
        "before",
        ["after"] * 2,
        [str(i) for i in range(9)],
        ["abc", None],
        ["a" * 257],
        [f'["{i}{"长" * 200}"]' for i in range(4)],
    ):
        assert store.read(ref, paths=bad)["error_code"] == "INVALID_ARGUMENT"
    for opts in (
        dict(search="a"),
        dict(path="after"),
        dict(directory=True),
        dict(offset=2),
        dict(limit=10),
    ):
        assert store.read(ref, paths=["after"], **opts)["error_code"] == "INVALID_ARGUMENT"
    for path in ("after[0:1]", "after[-1]", "bad."):
        assert store.read(ref, paths=[path])["error_code"] == "INVALID_PATH"
    for path in ("__proto__", "after.constructor", "before['__class__']"):
        assert store.read(ref, paths=["after", path])["error_code"] == "FORBIDDEN_PATH_SEGMENT"
    plain = store.save_serialized("plain text")
    assert store.read(plain, paths=["name"])["error_code"] == "RESULT_NOT_JSON"
    now[0] += 61
    assert store.read(ref, paths=["after"])["error_code"] == "RESULT_EXPIRED"


def test_array_columns_read_all_endpoint_evidence_without_repeating_paths():
    pair_args = [dict(from_pad="C18.1", to_pad=f"U1.{i}") for i in (8, 23, 35, 47)]
    compact, _ = call("board_neighborhood", board_path=DEMO, pairs=pair_args, include_routes=True)
    args = dict(result_ref=compact["result_ref"], path="baseline.pairs")
    columns = ["to_pad", "distance_mm", "copper_path.length_mm", "copper_path.layer_changes"]
    page, text = call("xref_slice", **args, columns=columns)
    assert page["columns"] == columns and page["next_offset"] is None and page["done"]
    assert len(text.encode()) < 512 and len(page["rows"]) == page["total_items"] == 4
    assert page["rows"] == [
        [
            p["to_pad"],
            p["distance_mm"],
            p["copper_path"]["length_mm"],
            p["copper_path"]["layer_changes"],
        ]
        for p in compact["baseline"]["pairs"]
    ]
    # XY and saved copper routing give different orderings on this board.
    assert min(page["rows"], key=lambda row: row[1])[0] == "U1.35"
    assert min(page["rows"], key=lambda row: row[2])[0] == "U1.23"
    assert call("xref_slice", **args, columns=columns)[1] == text


def test_array_columns_keep_missing_oversized_and_null_distinct(monkeypatch):
    store = ResponseStore()
    monkeypatch.setattr(server, "_RESPONSE_STORE", store)
    records = [
        {"id": 0, "data": [{"U1.1": None}], "name": "字" * 3500, "meta": ["long"] * 10000},
        {"id": 1, "data": [], "name": "short", "meta": [1, 2]},
        {"id": 2, "data": [{"U1.1": 0.0}], "name": None, "meta": False},
    ]
    ref = store.save({"results": records})
    columns = ["id", 'data[0]["U1.1"]', "name", "meta"]
    args = dict(result_ref=ref, path="results", columns=columns)
    result, text = call("xref_slice", **args)
    assert len(text.encode()) <= 4096
    assert result["rows"] == [
        [0, None, None, None],
        [1, None, "short", [1, 2]],
        [2, 0.0, None, False],
    ]
    assert result["missing_cells"] == [[1, 1]]
    assert result["omitted_cells"] == [[0, 2], [0, 3]]
    result["rows"][1][3].clear()
    result["columns"].pop()
    again, other = call("xref_slice", **args)
    assert other == text and again["columns"] == columns
    later, _ = call("xref_slice", **args, offset=1, limit=1)
    assert later["missing_cells"] == [[1, 1]] and "omitted_cells" not in later
    assert later["rows"] == [[1, None, "short", [1, 2]]] and later["next_offset"] == 2
    tail, _ = call("xref_slice", **args, offset=100)
    assert tail["rows"] == [] and tail["done"] and tail["next_offset"] is None
    data, _ = call("xref_slice", result_ref=ref, path="results[0].name", limit=3)
    assert data["value"] == "字" * 3 and data["next_offset"] == 3


def test_array_columns_random_access_pagination_and_validation():
    store = ResponseStore()
    data = [{"id": i, "nets": ["GND", "数" * 30], "drop": i / 10} for i in range(300)]
    columns = ["nets[1]", "drop", "id"]
    ref = store.save(data)

    def page(start):
        result = store.read(ref, columns=columns, offset=start, limit=12000)
        assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 4096
        assert result["total_items"] == len(data) and result["offset"] == start
        return result

    starts, rows = [], []
    while len(rows) < len(data):
        starts.append(len(rows))
        result = page(len(rows))
        assert result["rows"] and "omitted_cells" not in result and "missing_cells" not in result
        rows.extend(result["rows"])
        assert result["next_offset"] == (len(rows) if len(rows) < len(data) else None)
    assert len(starts) > 1
    assert rows == [[x["nets"][1], x["drop"], x["id"]] for x in data]
    with ThreadPoolExecutor(max_workers=4) as pool:
        slices = list(pool.map(page, starts[::-1]))
    assert [x for q in slices[::-1] for x in q["rows"]] == rows

    for bad in ([], ["id", "id"], "id", [None], ["x" * 257], [f"id{n}" for n in range(9)]):
        assert store.read(ref, columns=bad)["error_code"] == "INVALID_ARGUMENT"
    for bad in (dict(paths=["a"]), dict(search="id"), dict(directory=True), dict(path="[0]")):
        assert store.read(ref, columns=columns, **bad)["error_code"] == "INVALID_ARGUMENT"
    for bad in ("nets[-1]", "nets[0:1]", "foo."):
        assert store.read(ref, columns=[bad])["error_code"] == "INVALID_PATH"
    for bad in ("__proto__", "a.__class__", 'nets["constructor"]'):
        assert store.read(ref, columns=[bad])["error_code"] == "FORBIDDEN_PATH_SEGMENT"
    assert store.read(ref, columns=["id"], budget=50)["error_code"] == "INVALID_ARGUMENT"
    store.clear()
    assert store.read(ref, columns=columns)["error_code"] == "RESULT_EXPIRED"


def test_oversized_stored_children_yield_paths_then_bounded_rows(monkeypatch):
    store = ResponseStore()
    monkeypatch.setattr(server, "_RESPONSE_STORE", store)
    values = [{"pin": f"U1.{i}", "name": "测试" * 35} for i in range(250)]
    key = store.save({"large": {"pins": values}})
    root, text = call("xref_slice", result_ref=key)
    assert len(text) < 300 and root["directory"][0]["path"] == "large"
    rows = []
    offset = 0
    while offset is not None:
        page, text = call("xref_slice", result_ref=key, path="large.pins", offset=offset, limit=250)
        assert len(text.encode()) <= 4096 and page["value"]
        rows += page["value"]
        offset = page["next_offset"]
    assert rows == values
    search, txt = call("xref_slice", result_ref=key, search="测试", limit=100)
    assert len(txt.encode()) <= 4096 and search["matches_truncated"]
    assert search["next_offset"] == len(search["matches"])
    hits = []
    while True:
        assert search["total_matches"] == len(values)
        hits.extend(r["path"] for r in search["matches"])
        if search["done"]:
            break
        search, txt = call(
            "xref_slice", result_ref=key, search="测试", limit=250, offset=search["next_offset"]
        )
        assert len(txt.encode()) <= 4096
    assert hits == [f"large.pins[{i}].name" for i in range(250)]
    assert store.read(key, offset=10**30)["done"]
    huge = store.save({"key" * 5000: "A", "small": "A"})
    out, text = call("xref_slice", result_ref=huge, search="A")
    assert out["matches"][0].get("path_omitted") and len(text) < 500
    assert store.read(key, path="large.pins", limit=250)["value"] == values
    monkeypatch.setattr(server, "_RESPONSE_STORE", ResponseStore(max_result_chars=100))
    result = server._compact_if_oversized(
        "eprjphys_board_sanity",
        {"ok": True, "data": values},
        response_detail="compact",
        compact_threshold_bytes=512,
    )
    assert result["truncated"] and result["details_omitted"] and "data" not in result


def test_repeated_trials_can_request_only_aligned_changes(capsys, tmp_path):
    options = dict(
        pairs=[
            dict(from_pad="C18.2", to_pad="U1.36"),
            dict(from_pad="C18.1", to_pad="U1.35"),
        ],
        moves=[dict(refdes="C18", dx_mm=0.5, rotate_deg=90)],
    )
    initial, initial_text = call("board_neighborhood", board_path=DEMO, **options)
    params = dict(options, response_detail="changes")
    smaller, text = call("board_neighborhood", board_ref=initial["board_ref"], **params)
    assert smaller["result_ref"] == initial["result_ref"]
    assert smaller["relative_to"] == "saved_board"
    assert "baseline" not in smaller and "preview" not in smaller
    assert len(text) < len(initial_text) * 0.6
    assert smaller["pair_order"] == [["C18.2", "U1.36"], ["C18.1", "U1.35"]]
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
    assert main(["board", "neighborhood", DEMO, "--config", str(config), "--changes-only"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        k: v for k, v in smaller.items() if k not in {"result_ref", "board_ref"}
    }
    for name, required in (("board_neighborhood", "moves"), ("power_resistance", "after_board")):
        msg = rpc(
            "tools/call",
            name="eprjphys_" + name,
            arguments=dict(board_path=DEMO, response_detail="changes"),
        )["result"]
        assert msg["isError"] and required in msg["content"][0]["text"]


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
    result, msg = call("board_neighborhood", response_detail="changes", **args)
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
        "neighborhood",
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
    # The 1 mm plan checks the observed 3.81 mm motion. It cannot repair
    # the missing saved copper, or replace the actual displacement.
    planned = dict(refdes="U1", dx_mm=1)
    verified, _ = call("board_neighborhood", moves=[planned], **args)
    assert verified["delta"] == result["delta"]
    assert verified["summary"]["pose_check"]["max_abs_pair_error_mm"] == 2.81
    assert verified["pose_check"]["rows"][0] == ["U1", [2.81, 0], 0, 2.81]
    invalid = rpc(
        "tools/call",
        name="eprjphys_board_neighborhood",
        arguments=dict(args, moves=[planned, planned]),
    )
    assert invalid["result"]["isError"]
    assert "Repeated U1" in invalid["result"]["content"][0]["text"]
    f.write_bytes(f.read_bytes().replace(b"+3V3", b"+3V2"))
    mismatch = rpc("tools/call", name="eprjphys_board_neighborhood", arguments=args)
    assert mismatch["result"]["isError"]
    assert "nets have changed" in mismatch["result"]["content"][0]["text"]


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


def test_kicad_project_selection_motion_and_fixed_ports_share_read_only_scope(tmp_path):
    from test_whatif_and_kicad import KICAD_2LAYER, KICAD_4LAYER

    sources = {
        tmp_path / "a.kicad_pcb": KICAD_2LAYER,
        tmp_path / "b.kicad_pcb": KICAD_4LAYER,
        tmp_path / "b.kicad_pro": "{}",
    }
    for path, text in sources.items():
        path.write_text(text, encoding="utf8")
    directory, _ = call("board_neighborhood", board_path=str(tmp_path))
    assert [r[:2] for r in directory["rows"]] == [[1, "a"], [2, "b"]]
    motion, _ = call(
        "board_neighborhood",
        board_path=str(tmp_path),
        pcb_index=1,
        moves=[dict(refdes="R1", rotate_deg=90, dx_mm=1)],
    )
    assert motion["baseline"]["components"][0]["pads"][0][2:] == [10, -6]
    assert motion["preview"]["components"][0]["pads"][0][2:] == [12, -5]
    part, _ = call(
        "board_neighborhood", board_path=str(tmp_path), pcb_index=2, view="pads", refs=["J2"]
    )
    assert {r[-1] for r in part["rows"]} == {"ok", "nonconductive"}
    ports = [dict(from_pad="J1.1", to_pad="U1.1")]
    args = dict(board_ref=part["board_ref"], pairs=ports)
    saved, _ = call("board_neighborhood", include_routes=True, **args)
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
    # Keep an unrelated footprint record in the sheet stream with the same ID.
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
    directory, _ = call("board_neighborhood", board_path=str(path), view="boards")
    assert directory["page"]["total"] == (2 if kind == "two_epcb" else 1)
    assert directory["rows"][0] == [1, "mcp_cli_int_board", 2, 2]
    pads, _ = call("board_neighborhood", board_path=str(path), view="pads", pcb_index=1)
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


@pytest.mark.parametrize("kind", ["directory", "archive", "stream", "members"])
def test_shared_ids_never_mix_geometry_across_pcbs(tmp_path, capsys, kind):
    source = str(_multiboard(tmp_path, kind))
    initial, text = call("board_neighborhood", board_path=source)
    assert initial["selection_required"] and "board_ref" not in initial
    assert initial["rows"] == [[1, "First", 2, 2], [2, "Second", 2, 2]]
    assert "pcb_int" not in text and "pcb_two" not in text
    single, _ = call("board_neighborhood", board_path=source, view="boards", search="second")
    assert single["rows"] == [[2, "Second", 2, 2]]
    first, _ = call("board_neighborhood", board_path=source, pcb_index=1)
    second, _ = call("board_neighborhood", board_path=source, pcb_index=2)
    ref = first["board_ref"]
    assert ref != second["board_ref"]
    assert first["board_name"] == "First" and second["board_name"] == "Second"
    pins, _ = call("board_pinout", board_ref=ref, view="pins")
    assert pins["project_digest"]["source_kind"] == "selected_pcb"
    assert pins["project_digest"]["pcb_index"] == 1
    assert pins["page"]["total"] == 2
    graph, _ = call("board_topology", profile="standard", board_ref=ref, view="devices")
    assert graph["pcb_index"] == 1 and graph["board_ref"] == ref
    # One-pin test points have pin records but are not graph devices.
    assert graph["source_kind"] == "selected_pcb" and graph["rows"] == []
    # The fixture has two PCBs but no project pages. Never infer an archive graph
    # by merging the repeated designators or mixing the two geometries.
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
        ("board_neighborhood", dict(board_path=source, view="space")),
        ("board_neighborhood", dict(board_path=source, pcb_index=3)),
        ("power_resistance", dict(board_ref=ref, after_board_path=source, **opts)),
        ("power_resistance", dict(board_path=source, **opts)),
    ]:
        msg = rpc("tools/call", name="eprjphys_" + tool, arguments=args)["result"]
        assert msg["isError"] and "pcb_index" in msg["content"][0]["text"]
    for tool, extra in (("board_sanity", {}), ("board_neighborhood", {"pcb_index": 2})):
        err = rpc(
            "tools/call",
            profile="standard",
            name="eprjphys_" + tool,
            arguments=dict(board_ref=ref, **extra),
        )
        assert err["result"]["structuredContent"]["error_code"] == "HANDLE_CONFLICT"
    assert main(["board", "neighborhood", source, "--pcb-index", "2"]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli == {k: v for k, v in second.items() if k != "board_ref"}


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
    # U1 occurs on both boards. J9 is only present on a project page.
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


@pytest.mark.parametrize(
    "tool,profile,options",
    [
        ("board_neighborhood", PROFILE, dict(view="pads", refs=["U1"], page_size=2)),
        ("board_neighborhood", PROFILE, dict(view="catalog", limit=2)),
        ("board_pinout", PROFILE, dict(view="pins", designators=["U1"], limit=2)),
        (
            "board_pinout",
            PROFILE,
            dict(view="pins", designators=["U1"], limit=2, format="csv", include_pcb_parity=False),
        ),
        ("board_topology", "standard", dict(view="devices", limit=2)),
    ],
)
def test_page_references_freeze_filters_and_allow_parallel_random_access(tool, profile, options):
    first, raw = call(tool, profile=profile, board_path=DEMO, **options)
    board, _ = call("board_neighborhood", board_path=DEMO, pcb_index=1)
    selected = call(tool, profile=profile, board_path=DEMO, pcb_index=1, **options)
    reused = call(tool, profile=profile, board_ref=board["board_ref"], **options)
    assert selected[1] == reused[1] == raw
    if tool == "board_neighborhood":
        alias = dict(options)
        if "page_size" in alias:
            alias["limit"] = alias.pop("page_size")
        else:
            alias["page_size"] = alias.pop("limit")
        assert call(tool, board_path=DEMO, **alias)[1] == raw
    token = first["page_ref"]
    assert token.startswith("q_") and "sha256" not in raw and "content_hash" not in raw
    assert list(first)[-1] == "page_ref"
    assert first["page"]["next_offset"] == 2
    expected = {}
    for offset in (0, 2, 6):
        expected[offset] = call(tool, profile=profile, board_path=DEMO, **options, offset=offset)[0]
        assert expected[offset]["page_ref"] == token

    def read(offset):
        data, text = call(tool, profile=profile, page_ref=token, offset=offset)
        assert data["page_ref"] == token
        for name in ("page", "columns", "rows", "csv", "board_ref", "view"):
            assert data.get(name) == expected[offset].get(name)
        if tool == "board_pinout":
            assert "counts" not in data["project_digest"]
            assert data["project_digest"]["source_kind"] == first["project_digest"]["source_kind"]
        if tool == "board_neighborhood":
            assert "summary" not in data
        return text

    offsets = [6, 0, 2, 6, 2, 0, 0, 6, 2]
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(read, offsets))
    assert len(set(replies)) == 3
    tail, _ = call(tool, profile=profile, page_ref=token, offset=first["page"]["total"] - 1)
    assert tail["page"]["returned"] == 1 and "page_ref" not in tail
    smaller, _ = call(
        tool, profile=profile, page_ref=token, offset=3, limit=1, response_detail="full"
    )
    assert smaller["page"]["returned"] == 1
    assert read(2) == replies[2]


def _page_failure(tool, **arguments):
    out = rpc("tools/call", name="eprjphys_" + tool, arguments=arguments)
    assert out["result"]["isError"]
    error = out["result"]["structuredContent"]
    assert not error["executed"]
    return error


def test_page_references_accept_identical_echoes_without_mutating_selection():
    query = dict(
        view="pads",
        refs=["C18", "U1"],
        nets=["GND"],
        columns=["pad", "net", "x_mm", "y_mm"],
        page_size=2,
    )
    first, _ = call("board_neighborhood", board_path=DEMO, **query)
    resume = dict(page_ref=first["page_ref"], offset=first["page"]["next_offset"])
    expected = call("board_neighborhood", **resume)
    echo = dict(board_ref=first["board_ref"], **query)
    assert call("board_neighborhood", **resume, **echo) == expected
    echo.pop("refs")
    echo.pop("nets")
    assert call("board_neighborhood", **resume, **echo) == expected
    for change in (
        dict(view="catalog"),
        dict(refs=["U1"]),
        dict(nets=["3V3"]),
        dict(columns=list(reversed(query["columns"]))),
        dict(include_routes=False),
        dict(board_ref="unrelated"),
        dict(board_path=DEMO),
    ):
        err = _page_failure("board_neighborhood", **resume, **(echo | change))
        assert err["error_code"] == "HANDLE_CONFLICT"
    assert call("board_neighborhood", **resume) == expected
    assert call("board_neighborhood", **resume, limit=1)[0]["rows"] == expected[0]["rows"][:1]


def test_page_references_reject_filter_injection_and_outdated_sheet_only_reads(tmp_path):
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
    token = first["page_ref"]
    query = dict(page_ref=token, offset=2)
    assert _page_failure("board_neighborhood", **query)["error_code"] == "HANDLE_CONFLICT"
    for args in (
        dict(pages=["B"]),
        dict(board_path=str(f)),
        dict(board_ref="x"),
        dict(view="parts"),
        dict(include_pcb_parity=True),
    ):
        assert _page_failure("board_pinout", **query, **args)["error_code"] == "HANDLE_CONFLICT"
    assert _page_failure("board_pinout", page_ref=token)["error_code"] == "HANDLE_CONFLICT"
    try_export = tmp_path / "copy.csv"
    err = rpc(
        "tools/call",
        profile="standard",
        name="eprjphys_board_pinout",
        arguments={**query, "out_path": str(try_export)},
    )
    assert err["result"]["isError"] and not try_export.exists()
    call("board_pinout", **query)
    # A sheet-only change can leave all PCB geometry intact, even the file size and mtime.
    saved = f.stat()
    save_sheet(b"+5V0")
    assert f.stat().st_size == saved.st_size
    os.utime(f, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    conflict = _page_failure("board_pinout", **query)
    assert conflict["error_code"] == "HANDLE_CONFLICT" and "board_path" in conflict["next_action"]
    assert "fingerprint" not in json.dumps(conflict)
    fresh, _ = call(
        "board_pinout", board_path=str(f), view="pins", nets=["+5V0"], include_pcb_parity=False
    )
    assert fresh["rows"] and all(row[3] == "+5V0" for row in fresh["rows"])
    f.unlink()
    assert _page_failure("board_pinout", **query)["error_code"] == "HANDLE_CONFLICT"
    server.reset_runtime_stores()
    assert _page_failure("board_pinout", **query)["error_code"] == "HANDLE_NOT_FOUND"


def test_page_references_include_multiboard_document_order_and_selection(tmp_path):
    source = _multiboard(tmp_path, "directory")
    boards, _ = call("board_neighborhood", board_path=str(source), view="boards", page_size=1)
    second, _ = call("board_neighborhood", page_ref=boards["page_ref"], offset=1)
    assert second["rows"][0][:2] == [2, "Second"]
    first, _ = call("board_neighborhood", board_path=str(source), pcb_index=2, view="pads", limit=1)
    other, _ = call("board_neighborhood", board_path=str(source), pcb_index=1, view="pads", limit=1)
    assert other["page_ref"] != first["page_ref"]
    repeated, _ = call("board_neighborhood", board_ref=first["board_ref"], view="pads", limit=1)
    assert repeated == first
    more, _ = call("board_neighborhood", page_ref=first["page_ref"], offset=1)
    assert more["board_ref"] == first["board_ref"] and more["pcb_index"] == 2
    assert more["rows"][0][0] == "U1.1"
    query = dict(page_ref=first["page_ref"], offset=1)
    assert call("board_neighborhood", **query, pcb_index=2, board_ref=first["board_ref"])[0] == more
    for args in (dict(pcb_index=1), dict(board_ref=other["board_ref"])):
        assert (
            _page_failure("board_neighborhood", **query, **args)["error_code"] == "HANDLE_CONFLICT"
        )
    left, right = source / "PCB/board.epcb2", source / "PCB/next.epcb2"
    a, b = left.read_bytes(), right.read_bytes()
    left.write_bytes(b)
    right.write_bytes(a)
    for token in (boards["page_ref"], first["page_ref"]):
        assert (
            _page_failure("board_neighborhood", page_ref=token, offset=1)["error_code"]
            == "HANDLE_CONFLICT"
        )


@pytest.mark.parametrize("tool", ["board_neighborhood", "power_resistance"])
@pytest.mark.parametrize("side", [0, 1])
def test_two_saved_board_references_match_paths_and_verify_both_versions(tmp_path, tool, side):
    boards = [_write_mini_eprj3(tmp_path / f"board{i}.eprj3") for i in range(2)]
    paths = [folder / "PCB/board.epcb2" for folder in boards]
    paths[1].write_bytes(paths[1].read_bytes().replace(b'"width":60', b'"width":80'))
    refs = [
        call("board_neighborhood", board_path=str(path), view="pads")[0]["board_ref"]
        for path in boards
    ]
    args = dict(pairs=[dict(from_pad="J1.1", to_pad="U1.1")])
    if tool == "board_neighborhood":
        args["include_routes"] = True
    else:
        args.update(dx_mm=0.2, check_dx_mm=0.1)
    known, _ = call(tool, board_path=str(boards[0]), after_board_path=str(boards[1]), **args)
    request = dict(board_ref=refs[0], after_board_ref=refs[1], **args)
    paired, raw = call(tool, **request)
    assert known == paired and paired["board_changed"]
    assert "hash" not in raw
    for constraint in (dict(after_board_path=str(boards[0])), dict(after_pcb_index=1)):
        assert _page_failure(tool, **request, **constraint)["error_code"] == "HANDLE_CONFLICT"
    patch_ref = server.get_handle_store().register(
        "fake-patch", prefix="p", payload={"board_path": str(boards[1])}
    )
    assert (
        _page_failure(tool, **{**request, "after_board_ref": patch_ref})["error_code"]
        == "HANDLE_CONFLICT"
    )
    with_edits = paths[side]
    stat = with_edits.stat()
    original = with_edits.read_bytes()
    with_edits.write_bytes(
        original.replace(b'"width":60', b'"width":70').replace(b'"width":80', b'"width":90')
    )
    os.utime(with_edits, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    err = _page_failure(tool, **request)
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


@pytest.mark.parametrize(
    "command,view,selected",
    [
        ("neighborhood", "catalog", ["x_mm", "refdes"]),
        ("neighborhood", "nets", ["net", "unresolved"]),
        ("neighborhood", "pads", ["pad", "status", "net"]),
        ("neighborhood", "tiles", ["parts", "xmin_mm"]),
        ("neighborhood", "outline", ["ring", "edge"]),
        ("neighborhood", "boards", ["name", "pcb_index"]),
        ("pinout", "pins", ["pin", "designator", "pcb_net"]),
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
    if "page_ref" in result:
        assert result["page_ref"] != reference["page_ref"]
        more, _ = call(name, profile=profile, page_ref=result["page_ref"], offset=2)
        assert more["columns"] == selected and more["page"]["offset"] == 2
    flags = [x for key in selected for x in ("--column", key)]
    assert main(["board", command, DEMO, "--view", view, "--limit", "2", *flags]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["columns"] == selected and cli["rows"] == result["rows"]


def test_columns_preserve_mismatch_notice_and_csv_header_and_block_full_export(tmp_path, capsys):
    args = dict(board_path=DEMO, view="pins", designators=["C18"])
    narrow, _ = call("board_pinout", columns=["pin"], **args)
    assert narrow["rows"] == [["1"], ["2"]] and "view=pads" in narrow["pcb_note"]
    csv, _ = call("board_pinout", columns=["pin", "designator"], format="csv", **args)
    assert csv["csv"] == "pin,designator\n1,C18\n2,C18\n"
    assert (
        main(
            [
                "board",
                "pinout",
                DEMO,
                "--view",
                "pins",
                "--designators",
                "C18",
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
    assert capsys.readouterr().out == csv["csv"]
    output = tmp_path / "export.csv"
    data = rpc(
        "tools/call",
        profile="standard",
        name="eprjphys_board_pinout",
        arguments={**args, "columns": ["pin"], "out_path": str(output)},
    )
    assert data["result"]["isError"] and not output.exists()
    bad = rpc("tools/call", name="eprjphys_board_pinout", arguments={**args, "columns": ["gnd"]})
    assert bad["result"]["isError"] and "pcb_net" in bad["result"]["content"][0]["text"]


def test_document_order_change_invalidates_scoped_handle_even_for_identical_pcbs(tmp_path):
    source = _multiboard(tmp_path, "directory")
    pcb = source / "PCB/board.epcb2"
    other = source / "PCB/next.epcb2"
    other.write_bytes(pcb.read_bytes().replace(b"pcb_int", b"pcb_two"))
    first, _ = call("board_neighborhood", board_path=str(source), pcb_index=1)
    second, _ = call("board_neighborhood", board_path=str(source), pcb_index=2)
    assert first["board_ref"] != second["board_ref"]
    one, two = pcb.read_bytes(), other.read_bytes()
    pcb.write_bytes(two)
    other.write_bytes(one)
    err = rpc(
        "tools/call",
        name="eprjphys_board_neighborhood",
        arguments={"board_ref": first["board_ref"]},
    )
    assert err["result"]["structuredContent"]["error_code"] == "HANDLE_CONFLICT"
