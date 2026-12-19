"""Per-excitation DC reuse on a single immutable board snapshot."""

from __future__ import annotations

import importlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from eprjphys.core.ir import Pad
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.mcp import project_cache, server
from eprjphys.solvers.pad_resistance import pad_resistance
from test_mcp_cli_integration import _write_mini_eprj3
from test_pad_probes import PAIRS, TOP, pair, strip
from test_project_queries import call


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    server.reset_runtime_stores()
    yield
    server.reset_runtime_stores()
    reset_default_tracker()


@pytest.fixture
def counts(monkeypatch):
    module = importlib.import_module("eprjphys.solvers.pad_resistance")
    calls = dict.fromkeys(("_BoardGeometryIndex", "_mesh_for_pitch", "_solve"), 0)

    def wrap(name, original):
        def counted(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        return counted

    for name in calls:
        monkeypatch.setattr(module, name, wrap(name, getattr(module, name)))
    return calls


def _port(data):
    return data["baseline"]["results"][0]


def test_new_pitch_reuses_coarse_port_and_fine_readings_are_independent(tmp_path, counts):
    path = _write_mini_eprj3(tmp_path / "test.eprj3")
    loader = dict(board_path=str(path), response_detail="full")
    p = dict(from_pad="J1.1", to_pad="U1.1")

    def run(pairs, **opts):
        return call("power_resistance", **loader, pairs=pairs, **opts)[0]

    row = _port(run([p], dx_mm=0.3))
    assert row["status"] == "solved"
    row["balance"]["passed"] = False
    row["sinks"].clear()
    both = _port(run([p], dx_mm=0.3, check_dx_mm=0.2))
    assert list(counts.values()) == [2, 2, 2] and both["balance"]["passed"]
    assert both["sinks"] and both["mesh_check"]["status"] == "solved"
    fine = _port(run([p], dx_mm=0.2))
    assert list(counts.values()) == [2, 2, 2]
    assert fine["resistance_mohm"] == both["mesh_check"]["resistance_mohm"]
    assert not fine.keys() & {"change_mohm", "change_pct", "mesh_check"}
    explicit = _port(run([p], dx_mm=0.3, current_a=0.01, temp_c=25, grid_origin_mm=[0, 0]))
    assert explicit == {k: v for k, v in both.items() if k != "mesh_check"}
    reverse = dict(from_pad=p["to_pad"], to_pad=p["from_pad"])
    result = run([reverse, p], dx_mm=0.3)["baseline"]["results"]
    assert list(counts.values()) == [3, 3, 3]
    assert result[0]["sources"] == ["U1.1"] and result[1] == explicit
    assert run([p, reverse], dx_mm=0.3)["baseline"]["results"] == result[::-1]
    assert list(counts.values()) == [3, 3, 3]
    diagnostic = project_cache.cache_info()
    assert diagnostic["dc_port_hits"] == 6 and diagnostic["dc_port_misses"] == 3
    assert "J1.1" not in json.dumps(diagnostic)


def test_currents_temp_origin_grid_limit_and_different_file_never_alias(tmp_path, counts):
    source = _write_mini_eprj3(tmp_path / "a.eprj3")
    total = project_cache.cache_info()
    assert total["dc_port_hits"] == total["dc_port_misses"] == 0

    def read(**opts):
        return _port(
            call(
                "power_resistance",
                board_path=str(source),
                pairs=[pair("J1.1", "U1.1")],
                response_detail="full",
                dx_mm=0.3,
                **opts,
            )[0]
        )

    before = read()
    assert read(current_a=0.03)["requested_current_a"] == 0.03
    assert read(temp_c=50)["resistance_mohm"] > before["resistance_mohm"]
    assert read(grid_origin_mm=[0.1, 0.2])["grid_lower_mm"] != before["grid_lower_mm"]
    assert read(max_grid_cells=1)["status"] == "unresolved"
    assert counts["_solve"] == 5 and project_cache.cache_info()["dc_port_hits"] == 0
    pcb = source / "PCB" / "board.epcb2"
    saved = pcb.stat()
    pcb.write_bytes(pcb.read_bytes().replace(b'"width":60', b'"width":20'))
    os.utime(pcb, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert read()["resistance_mohm"] > before["resistance_mohm"]
    assert counts["_solve"] == 6 and project_cache.cache_info()["dc_port_hits"] == 0


def test_simultaneous_excitations_do_not_reuse_independent_drop_or_other_board(counts):
    board = strip()
    board.pads.append(Pad("U1", "9", "PWR", TOP, 5, 1, 1, 2))
    snapshot = project_cache.Project(Path("memory"), b"demo")
    reuse = snapshot.measure_dc_port
    sinks = [dict(pad="U1.8", current_a=0.02), dict(pad="U1.9", current_a=0.01)]

    def multi(values):
        return _port(
            pad_resistance(board, sources=["J1.1"], sinks=values, dx_mm=0.2, _reuse_port=reuse)
        )

    ref = multi(sinks)
    assert multi(sinks) == ref and counts["_solve"] == 1
    assert multi(sinks[::-1])["sinks"] == sinks[::-1] and counts["_solve"] == 2
    changed = [sinks[0], dict(sinks[1], current_a=0.03)]
    assert multi(changed)["sink_drops_mv"] != ref["sink_drops_mv"]
    assert counts["_solve"] == 3
    row = _port(pad_resistance(board, pairs=PAIRS, current_a=0.02, dx_mm=0.2, _reuse_port=reuse))
    assert row["sink_drops_mv"]["U1.8"] < ref["sink_drops_mv"]["U1.8"]
    assert counts["_solve"] == 4
    broken = strip()
    broken.polygons.clear()
    report = pad_resistance(
        board, after=broken, pairs=PAIRS, current_a=0.02, dx_mm=0.2, _reuse_port=reuse
    )
    assert report["after"]["results"][0]["status"] == "unresolved" and report["delta"] == [None]
    assert counts["_solve"] == 5


def test_port_lru_is_bounded_and_only_caches_solved_values(monkeypatch):
    monkeypatch.setattr(project_cache, "_MAX_DC_PORTS", 2)
    snap = project_cache.Project(Path("memory"), b"snapshot")
    misses = []

    def get(k, status="solved"):
        def solve():
            misses.append(k)
            return dict(status=status, reading=k)

        return snap.measure_dc_port((k,), solve)

    for i in (1, 2, 1, 3, 2):
        get(i)
    assert misses == [1, 2, 3, 2] and project_cache.cache_info()["dc_port_evictions"] == 2
    get(4, "unresolved")
    assert get(4)["status"] == "solved" and misses[-2:] == [4, 4]
    monkeypatch.setattr(project_cache, "_MAX_SAVED_BYTES", 128)
    snap.measure("other", {}, lambda: dict(baseline="X" * 100))
    assert snap._saved_bytes + snap._port_bytes <= 128
    assert not snap._dc_ports
    project_cache.clear_projects()
    assert project_cache.cache_info()["dc_port_hits"] == 0


def test_concurrent_reader_reorders_two_excitations_without_solving_again(tmp_path, counts):
    path = _write_mini_eprj3(tmp_path / "c.eprj3")
    first = pair("J1.1", "U1.1")
    other = pair("U1.1", "J1.1")

    def run(i):
        order = [first, other] if i % 2 else [other, first]
        response = call(
            "power_resistance",
            board_path=str(path),
            pairs=order,
            dx_mm=0.3,
            temp_c=25.0,
            response_detail="full",
        )[0]
        assert [v["sources"][0] for v in response["baseline"]["results"]] == [
            v["from_pad"] for v in order
        ]

    # Warm only the directory. No port readings should exist at this point.
    call("board_neighborhood", board_path=str(path), view="pads")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run, range(16)))
    assert list(counts.values()) == [1, 1, 2]
    assert project_cache.cache_info()["dc_port_hits"] == 2
