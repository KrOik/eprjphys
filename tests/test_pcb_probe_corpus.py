"""Opt-in board library checks. Supply an EPRJPHYS_EVAL_MANIFEST with tiers and file paths."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections import Counter
from pathlib import Path

import pytest
import shapely as sh

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.core.pinout import natural_sort_key
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.mcp import project_cache
from eprjphys.solvers.pad_probes import label
from eprjphys.solvers.padcheck_2d import trace_polygon, via_copper_polygon

_CLIENT = McpSyncTestClient(profile="pcb-probes")


def _cases():
    if not os.getenv("EPRJPHYS_EVAL_MANIFEST"):
        yield pytest.param(None, [], [], marks=pytest.mark.skip(reason="Optional board corpus"))
        return
    manifest = Path(os.environ["EPRJPHYS_EVAL_MANIFEST"])
    tiers = json.loads(manifest.read_text(encoding="utf-8-sig"))["tiers"]
    for rows in tiers.values():
        for entry in rows:
            if entry.get("file"):
                yield pytest.param(
                    manifest.parent / entry["file"],
                    entry.get("dc_probes", []),
                    entry.get("route_probes", []),
                    id=entry["id"],
                )


def _read(tool="board_neighborhood", **args):
    call_res = _CLIENT.call_tool("eprjphys_" + tool, args)
    result = parse_call_tool_dict(call_res)
    assert not call_res.is_error, result.get("error_code")
    text = call_res.content[0].text
    if args.get("response_detail") != "full" and not result.get("truncated"):
        assert len(text.encode()) <= 24_000
        assert all(word not in text for word in ("fingerprint", "content_hash"))
    assert json.loads(text) == result
    if result.get("truncated") and isinstance(result.get("resource_uri"), str):
        return _CLIENT.read_resource_json(result["resource_uri"])
    return result


def _pages(tool="board_neighborhood", **args):
    sizes = {"limit": 2000} if tool == "board_pinout" else {"page_size": 200}
    rows = []
    selection = {**args, **sizes}
    while True:
        value = _read(tool, **selection, offset=len(rows))
        page = value["page"]
        assert page["offset"] == len(rows)
        if "columns" in args:
            assert value["columns"] == args["columns"]
        if page["next_offset"] is not None:
            selection = {"page_ref": value["page_ref"]}
        if page.get("clipped_text"):
            assert page["returned"] == 1
            key = next(iter(sizes))
            value = _read(tool, **args, offset=len(rows), response_detail="full", **{key: 1})
        rows.extend(value["rows"])
        if page["next_offset"] is None:
            assert len(rows) == page["total"]
            return rows
        assert page["returned"] > 0 and page["next_offset"] == len(rows)


def _check_sheet_queries(path):
    """Check each page against the source records before project-wide deduplication."""
    from eprjphys.adapters.jlc_schematic import (
        _iter_archive_record_streams,
        _parse_jlc_schematic_documents,
    )

    if path.suffix.lower() not in {".epro2", ".zip"}:
        return
    records, titles, _ = _parse_jlc_schematic_documents(
        _iter_archive_record_streams(path), {}, unique_labels=True
    )
    if not records:
        return
    expected = {
        (p.page_title, p.designator.strip(), p.pin_number.strip())
        for p in records
        if p.designator.strip() and p.pin_number.strip()
    }
    assert len({name.casefold() for name in titles}) == len(titles)
    options = dict(board_path=str(path), include_pcb_parity=False)
    pages = _pages("board_pinout", **options, view="pages")
    assert {r[0] for r in pages} == set(titles)
    seen = set()
    for name, n_parts, n_pins, n_nets in pages:
        rows = _pages(
            "board_pinout",
            **options,
            view="pins",
            pages=[name],
            columns=["designator", "pin", "page", "net"],
        )
        assert len(rows) == n_pins and all(r[2] == name for r in rows)
        assert len({r[0] for r in rows}) == n_parts
        assert len({r[3] for r in rows if r[3]}) == n_nets
        seen.update((r[2], r[0], r[1]) for r in rows)
    assert len(seen) == sum(r[2] for r in pages)
    assert seen == expected


def _check_window_area(ref, board):
    outline = _read(board_ref=ref, view="outline")
    if outline["outline"]["status"] != "valid":
        assert outline["outline"]["area_mm2"] is None
        return
    area = _read(board_ref=ref, view="space")
    x, y, u, v = area["outline"]["bounds_mm"]
    mid = (x + u) / 2
    boxes = ([x - 1, y - 1, mid, v + 1], [mid, y - 1, u + 1, v + 1])
    halves = [_read(board_ref=ref, view="space", bbox_mm=box) for box in boxes]
    assert sum(h["region"]["area_mm2"] for h in halves) == pytest.approx(
        area["region"]["area_mm2"], abs=3e-6
    )
    for i, face in enumerate(area["rows"]):
        for k in (2, 3, 6):  # hull union, multiple coverage, keepout union
            assert sum(h["rows"][i][k] for h in halves) == pytest.approx(face[k], abs=3e-6)
        assert 0 <= face[4] <= 100
    assert sum(row[-1] for row in _pages(board_ref=ref, view="tiles")) == len(board.components)


def _check_feature_window(ref, index):
    # Cross-check one actual window per PCB without using any spatial tree or page cache.
    board, scene = index.board, index.scene
    center = index.lands[len(index.lands) // 2] if index.lands else None
    x, y = (center.x_mm, center.y_mm) if center else (0, 0)
    bounds = [x - 2, y - 2, x + 2, y + 2]
    rect = sh.box(*bounds)
    expected = {
        ("hull", i)
        for i, part in enumerate(board.components)
        if part.refdes in scene.hulls and scene.hulls[part.refdes].intersects(rect)
    }
    expected.update((f.kind, f.index) for f in scene.solids if f.shape.intersects(rect))
    for kind, i in scene.lines:
        if kind == "via":
            obj = board.vias[i]
            if max(abs(obj.x_mm - x), abs(obj.y_mm - y)) > 2 + obj.pad_mm / 2:
                continue
            shape = via_copper_polygon(obj)
        else:
            trace = board.traces[i]
            if math.dist((x, y), trace.start_mm) > (
                3 + math.dist(trace.start_mm, trace.end_mm) + trace.width_mm / 2
            ):
                continue
            shape = trace_polygon(trace)
        if shape.intersects(rect):
            expected.add((kind, i))
    summary = _read(
        board_ref=ref,
        view="space",
        bbox_mm=bounds,
        include_feature_counts=True,
        columns=["layer", "coverage_pct"],
    )
    assert Counter(summary["feature_counts"]) == Counter(kind for kind, _ in expected)
    rows = _pages(board_ref=ref, view="features", bbox_mm=bounds, columns=["kind", "index"])
    assert len(rows) == len(expected) and set(map(tuple, rows)) == expected


def _check_motion(ref, index):
    fixed = {}
    selected = None
    for p in index.lands:
        if (
            not p.refdes
            or not p.pin
            or p.refdes in index.duplicates
            or index.raw_counts[label(p)] != 1
            or p.refdes not in index.scene.hulls
        ):
            continue
        other = fixed.setdefault(p.net, p)
        if other.refdes != p.refdes and len(index.by_ref[p.refdes]) <= 8:
            selected = p, other
            break
    if selected is None:
        return
    pad, other = selected
    part = index.parts[pad.refdes]
    args = dict(
        board_ref=ref,
        pairs=[dict(from_pad=label(pad), to_pad=label(other))],
        moves=[dict(refdes=pad.refdes, dx_mm=0.6, dy_mm=-0.35, rotate_deg=90)],
    )
    expected = (part.x_mm + 0.6 - pad.y_mm + part.y_mm, part.y_mm - 0.35 + pad.x_mm - part.x_mm)
    full = _read(**args, response_detail="full")
    preview = full["preview"]["pairs"][0]
    assert preview["from_xy_mm"] == pytest.approx(expected, abs=1e-6)
    assert preview["distance_mm"] == pytest.approx(
        math.dist(expected, (other.x_mm, other.y_mm)), abs=2e-6
    )
    delta = _read(**args, response_detail="changes")
    assert delta["summary"] == full["summary"]
    assert delta["delta"]["distance_mm"] == full["delta"]["distance_mm"]
    assert "baseline" not in delta and delta["board_modified_on_disk"] is False
    # The native EDA handoff uses absolute anchor coordinates. Feed the
    # projected values back without letting a model transcribe the numbers.
    page = _read(
        "xref_slice",
        result_ref=delta["result_ref"],
        path="preview.components",
        columns=["refdes", "pose_mil"],
    )
    [[name, pose]] = page["rows"]
    assert name == part.refdes
    assert pose[:2] == pytest.approx(
        [(part.x_mm + 0.6) / 0.0254, (part.y_mm - 0.35) / 0.0254], abs=1e-8
    )
    assert pose[2] == pytest.approx((part.angle_deg + 90) % 360, abs=1e-6)
    again = _read(
        board_ref=ref,
        moves=[dict(refdes=name, pose_mil=pose)],
        pairs=args["pairs"],
        response_detail="full",
    )
    assert again["preview"]["pairs"][0]["from_xy_mm"] == pytest.approx(expected, abs=2e-6)
    assert again["preview"]["pairs"][0]["distance_mm"] == pytest.approx(
        preview["distance_mm"], abs=2e-6
    )


def _check_documents(path):
    documents = _pages(board_path=str(path), view="boards")
    assert documents
    handles = set()
    for i, *_ in documents:
        data = _read(board_path=str(path), pcb_index=i)
        ref = data["board_ref"]
        assert ref not in handles
        handles.add(ref)
        project = project_cache.read_project(path, i)
        board = project.board
        assert data["page"]["total"] == len(board.components)
        _check_window_area(ref, board)
        _check_feature_window(ref, project.pads)
        counts = Counter(p.refdes for p in board.pads if p.refdes)
        if counts:
            name = counts.most_common(1)[0][0]
            actual = _pages(board_ref=ref, view="pads", refs=[name])
            expected = sorted(
                (p for p in board.pads if p.refdes == name), key=lambda p: natural_sort_key(p.pin)
            )
            assert [r[0] for r in actual] == [label(p) for p in expected]
        _check_motion(ref, project.pads)


def _check_routes(path, options):
    """Verify saved-copper paths with separate requests in both directions."""
    import shapely as sh

    from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads

    assert not options.keys() - {"pcb_index", "pairs"}
    project = project_cache.read_project(path, options.get("pcb_index"))
    board = project.board
    atlas = CopperAtlas(board, layout_pads(board))
    barrels = {(v.net, v.x_mm, v.y_mm) for v in board.vias}
    barrels.update(
        (p.net, p.x_mm, p.y_mm) for p in board.pads if p.is_conductive and p.plated and p.drill_mm
    )

    def routes(pairs):
        params = {**options, "pairs": pairs, "include_routes": True, "response_detail": "full"}
        return _read(board_path=str(path), **params)["baseline"]["pairs"]

    selected = options["pairs"]
    forward = routes(selected)
    reverse = routes([dict(from_pad=q["to_pad"], to_pad=q["from_pad"]) for q in reversed(selected)])
    for pair, a, b in zip(selected, forward, reversed(reverse), strict=True):
        start, end = (project.pads.pad(pair[key]) for key in ("from_pad", "to_pad"))
        assert start.net == end.net and a["same_assigned_net"]
        route, rev = a["copper_path"], b["copper_path"]
        assert route["status"] == rev["status"] == "found"
        pts, layers = route["points_mm"], route["layers"]
        assert pts == rev["points_mm"][::-1] and layers == rev["layers"][::-1]
        assert pts[0][:2] == pytest.approx((start.x_mm, start.y_mm), abs=1e-6)
        assert pts[-1][:2] == pytest.approx((end.x_mm, end.y_mm), abs=1e-6)
        assert len(pts) == len(layers) and route["length_mm"] == rev["length_mm"]
        length = math.fsum(math.dist(x, y) for x, y in zip(pts, pts[1:], strict=False))
        assert length == pytest.approx(route["length_mm"], abs=1e-6)
        hops = 0
        for i, (x, y) in enumerate(zip(pts, pts[1:], strict=False)):
            if layers[i] != layers[i + 1]:
                hops += 1
                assert x[:2] == pytest.approx(y[:2], abs=1e-7)
                assert (start.net, *x[:2]) in barrels
            elif x[:2] != y[:2]:
                solid = atlas.solid(start.net, layers[i])
                line = sh.LineString((x[:2], y[:2]))
                if not solid.covers(line):
                    # Bound the tolerance buffer to this segment, even on a large plane.
                    xmin, ymin, xmax, ymax = line.bounds
                    region = sh.box(xmin - 0.1, ymin - 0.1, xmax + 0.1, ymax + 0.1)
                    clip = solid.intersection(region)
                    assert clip.buffer(1e-7).covers(line)
        assert hops == route["layer_changes"]


def _check_dc(path, options):
    """The manifest selects known connected ports, with optional finer grid checks."""
    assert not options.keys() - {
        "pcb_index",
        "pairs",
        "current_a",
        "dx_mm",
        "grid_origin_mm",
        "check_dx_mm",
        "max_grid_cells",
        "temp_c",
    }
    params = dict(board_path=str(path), **options)
    compact = _read("power_resistance", **params)
    full = _read("power_resistance", **params, response_detail="full")
    assert full["summary"] == compact["summary"]
    assert full["summary"]["unresolved"] == 0
    current = options.get("current_a", 0.01)
    for pair, row in zip(options["pairs"], full["baseline"]["results"], strict=True):
        for item in (row, row["mesh_check"]) if "check_dx_mm" in options else (row,):
            assert item["status"] == "solved" and item["balance"]["passed"]
            assert item["sources"] == [pair["from_pad"]]
            assert item["sinks"] == [dict(pad=pair["to_pad"], current_a=current)]
            assert item["source_current_a"] == pytest.approx(current, rel=2e-6)
            assert item["solved_current_a"] == pytest.approx(current)
            drop = item["sink_drops_mv"][pair["to_pad"]]
            assert drop == pytest.approx(current * item["resistance_mohm"], rel=2e-5)
            assert item["dissipation_w"] == pytest.approx(current * drop / 1000, rel=2e-5)
        if "check_dx_mm" in options:
            fine = row["mesh_check"]
            assert fine["change_mohm"] == pytest.approx(
                fine["resistance_mohm"] - row["resistance_mohm"]
            )
    if "check_dx_mm" in options:
        # Re-query the fine grid as primary, independent of the previous
        # reference grid. It must have neither change fields nor a mesh_check.
        finer = dict(params)
        finer["dx_mm"] = finer.pop("check_dx_mm")
        direct = _read("power_resistance", **finer, response_detail="full")
        for check, observed in zip(
            full["baseline"]["results"], direct["baseline"]["results"], strict=True
        ):
            fine = check["mesh_check"]
            assert not observed.keys() & {"change_mohm", "change_pct", "mesh_check"}
            assert observed["resistance_mohm"] == pytest.approx(fine["resistance_mohm"])
            assert observed["sink_drops_mv"] == pytest.approx(fine["sink_drops_mv"])
            assert observed["balance"]["passed"] and observed["grid_cells"] == fine["grid_cells"]


@pytest.mark.parametrize("path,dc_probes,route_probes", list(_cases()))
def test_saved_pcb_corpus(path, dc_probes, route_probes, tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    _CLIENT.reset()
    try:
        before = hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None
        _check_sheet_queries(path)
        _check_documents(path)
        for options in route_probes:
            _check_routes(path, options)
        for options in dc_probes:
            _check_dc(path, options)
        if before is not None:
            assert hashlib.sha256(path.read_bytes()).digest() == before
    finally:
        project_cache.clear_projects()
        _CLIENT.reset()
        reset_default_tracker()
