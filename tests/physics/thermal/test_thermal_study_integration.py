"""Thermal study, fast-lane HTTP, load inputs, operating point, and auto thermal priors
integration tests."""

from __future__ import annotations

import base64
import functools
import json
import os
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from shapely.geometry import box
from threadpoolctl import threadpool_info, threadpool_limits

from eprjphys.adapters import load_board
from eprjphys.core.dc_precheck import resolve_precheck
from eprjphys.core.device_fields import device_attributes
from eprjphys.core.intent import (
    DevicePowerIntent,
    LoadGroupIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.core.net_classification import supply_voltage_prior
from eprjphys.core.performance_mode import (
    MAX_SOLVE_SLOTS,
    active_solve_count,
    compute_performance_budget,
    performance_budget_scope,
)
from eprjphys.core.pinout import PinRecord
from eprjphys.core.power_draft import _compute_device_dissipations
from eprjphys.core.topology_parts import _role
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_bytes, demo_board_path
from eprjphys.orchestration.analysis import run_board_analysis
from eprjphys.orchestration.summaries import bundle_to_compact_dict
from eprjphys.server import thermal_study as ts
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.daemon import configure_daemon_blas_env
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.server.thermal_inputs import _enabled_sources
from eprjphys.server.thermal_study import (
    _apply_operating_point,
    _component_catalog_index,
    _devices,
    _resolve_pinout_for_board,
    thermal_catalog,
    thermal_trial,
)
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.dc_types import TerminalSpec
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.worker_runner import TerminableSolverRunner
from helpers.board_builders import _make_board_with_ic_footprints
from helpers.bridge_http import _post_json, _serve

pytestmark = pytest.mark.integration


# ===========================================================================
# Source: test_thermal_study.py
# ===========================================================================


@pytest.fixture(scope="module")
def demo_board():
    return load_board(demo_board_path())


@pytest.fixture(scope="module")
def demo_board_b64():
    return base64.b64encode(demo_board_bytes()).decode()


def test_thermal_trial_through_bridge(tmp_path, monkeypatch, demo_board_b64):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        status, meta = _post_json(
            url + "/api/v1/inspect",
            dict(filename="board.epro2", content_base64=demo_board_b64),
        )
        assert status == 200, meta
        token = meta["board_token"]

        def post(**body):
            return _post_json(url + "/api/v1/board/thermal", dict(board_token=token, **body))

        status, catalog = post(catalog=True)
        assert status == 200
        assert catalog["board_token"] == token
        assert any(d["ref"] == "U1" for d in catalog["components"])
        assert any(p["family"] == "SOT-89" for p in catalog["packages"])
        device = dict(refdes="U1", dissipation_w=0.15, package_family="LQFP-48")
        status, board_only = post(devices=[device], dx_mm=1)
        assert status == 200
        row = board_only["devices"][0]
        assert row["temperature_kind"] == "board_only"
        assert row["junction_temp_c"] is board_only["max_junction_temp_c"] is None
        assert row["margin_c"] is board_only["lowest_tj_margin_c"] is None
        assert post(devices=[dict(device, heatsink_rth_c_per_w=10)], dx_mm=1)[0] == 400
        # Exercise the heatsink path with an explicit test model.
        device.update(theta_jb_c_per_w=26, theta_jc_c_per_w=10, thermal_model_source="fixture")
        status, result = post(devices=[device], dx_mm=1)
        assert status == 200, result
        assert result["device_power_w"] == 0.15
        assert result["joule_power_w"] == 0
        assert len(result["fields"]) == 2
        assert all(len(f["temp_c"]) == result["nx"] * result["ny"] for f in result["fields"])
        hot = result["devices"][0]
        assert hot["model_kind"] == "2r"
        assert hot["temperature_kind"] == "junction_2r"
        assert hot["junction_temp_c"] > hot["board_temp_c"] > 25
        assert hot["heat_to_board_w"] + hot["heat_to_top_w"] == pytest.approx(0.15, abs=0.001)
        status, cooled = post(devices=[dict(device, heatsink_rth_c_per_w=10)], dx_mm=1)
        assert status == 200
        assert cooled["devices"][0]["junction_temp_c"] < hot["junction_temp_c"]
        for bad in (
            dict(devices=[device, device]),
            dict(devices=[dict(device, dissipation_w=-1)]),
            dict(devices=[dict(device, refdes="NOT_ON_BOARD")]),
            dict(devices=[device], convection="forced", airflow=0),
            dict(devices=[device], copper="false"),
            dict(devices=[device], joule=True, net="+5V"),
            dict(devices=[]),
        ):
            assert post(**bad)[0] == 400, bad
        status, again = post(devices=[device], dx_mm=1)
        assert again["devices"] == result["devices"]


def test_package_fallback_and_empty_junction():
    board = _make_board_with_ic_footprints()
    board.components[0] = replace(
        board.components[0], footprint="8" * 32, footprint_name="LQFP-48_L7.0-W7.0"
    )
    assert thermal_catalog(board)["components"][0]["family"] == "LQFP-48"
    grid = BoardDiscretization(board, 0.5)
    payload = dict(devices=[dict(refdes="R1", dissipation_w=0.01)])
    unmodeled = thermal_trial(board, payload, lambda dx: grid)["devices"][0]
    assert unmodeled["board_temp_c"] > 25
    assert unmodeled["margin_c"] is unmodeled["junction_temp_c"] is None


def test_dc_losses_and_boundary_switches():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 0.5)
    payload = dict(
        devices=[
            dict(
                refdes="U1",
                dissipation_w=0.5,
                tj_max_c=30,
                theta_jb_c_per_w=26,
                theta_jc_c_per_w=10,
            )
        ]
    )
    dc = dict(net="VDD_3V3", source_refs=["U1"], sink_refs=["Q1"], total_current_a=2)
    base = thermal_trial(board, payload, lambda dx: grid)
    assert base["devices"][0]["over_temp"]
    heated = thermal_trial(board, payload, lambda dx: grid, dc)
    assert heated["joule_power_w"] > 0 and heated["drop_mv"] > 0
    assert heated["peak_temp_c"] > base["peak_temp_c"]
    for extra in (dict(copper=False), dict(radiation=False)):
        trial = thermal_trial(board, payload | extra, lambda dx: grid)
        assert trial["peak_temp_c"] > base["peak_temp_c"]
    cool = thermal_trial(board, dict(payload, convection="forced", airflow=3), lambda dx: grid)
    assert cool["peak_temp_c"] < base["peak_temp_c"]


_BOARD_GRID_CACHE: dict[int, dict[tuple[float, int | None], BoardDiscretization]] = {}


def _memoized_grid_fn(board: BoardGeometry, *, max_grid_cells: int | None = None):
    """Return a memoized BoardDiscretization factory keyed by board identity and pitch."""
    board_id = id(board)
    board_cache = _BOARD_GRID_CACHE.get(board_id)
    if board_cache is None:
        board_cache = {}
        _BOARD_GRID_CACHE[board_id] = board_cache
        weakref.finalize(board, _BOARD_GRID_CACHE.pop, board_id, None)

    def _get_grid(pitch: float) -> BoardDiscretization:
        key = (round(float(pitch), 9), max_grid_cells)
        grid = board_cache.get(key)
        if grid is None:
            if max_grid_cells is None:
                grid = BoardDiscretization(board, pitch)
            else:
                grid = BoardDiscretization(board, pitch, max_grid_cells=max_grid_cells)
            board_cache[key] = grid
        return grid

    return _get_grid


@functools.lru_cache(maxsize=1)
def _make_compact_usb_probe_board() -> BoardGeometry:
    """Synthetic 4-layer 50.5x19.7mm USB debug probe PCB modeling DAPLINK geometry & stackup."""
    from eprjphys.core.ir import (
        BoardGeometry,
        BoardOutline,
        Component,
        CopperPolygon,
        NetInfo,
        Pad,
        PourRegion,
        StackupLayer,
        Via,
    )
    from eprjphys.core.units import oz_to_m

    outline = BoardOutline(
        exterior_mm=((0.0, 0.0), (50.5, 0.0), (50.5, 19.7), (0.0, 19.7), (0.0, 0.0))
    )
    stackup = [
        StackupLayer(name="Top Layer", index=1, kind="copper", thickness_m=oz_to_m(1.0)),
        StackupLayer(name="PP1", index=2, kind="dielectric", thickness_m=0.21e-3, material="FR4"),
        StackupLayer(name="GND", index=3, kind="copper", thickness_m=oz_to_m(0.5)),
        StackupLayer(name="Core", index=4, kind="dielectric", thickness_m=1.065e-3, material="FR4"),
        StackupLayer(name="VCC", index=5, kind="copper", thickness_m=oz_to_m(0.5)),
        StackupLayer(name="PP2", index=6, kind="dielectric", thickness_m=0.21e-3, material="FR4"),
        StackupLayer(name="Bottom Layer", index=7, kind="copper", thickness_m=oz_to_m(1.0)),
    ]
    polygons = [
        # Outer pours with realistic clearance islands
        CopperPolygon(
            net="+5V0",
            layer="Top Layer",
            exterior_mm=((7.8, 4.0), (13.0, 4.0), (13.0, 7.5), (7.8, 7.5), (7.8, 4.0)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="Top Layer",
            exterior_mm=((13.3, 3.9), (19.1, 3.9), (19.1, 8.4), (13.3, 8.4), (13.3, 3.9)),
        ),
        CopperPolygon(
            net="GND",
            layer="Top Layer",
            exterior_mm=((0.4, 0.4), (21.0, 0.4), (21.0, 19.3), (0.4, 19.3), (0.4, 0.4)),
            holes_mm=(((7.5, 1.0), (19.5, 1.0), (19.5, 8.8), (7.5, 8.8), (7.5, 1.0)),),
        ),
        CopperPolygon(
            net="GND",
            layer="Top Layer",
            exterior_mm=((36.0, 0.4), (50.1, 0.4), (50.1, 19.3), (36.0, 19.3), (36.0, 0.4)),
        ),
        # Inner solid GND & power planes
        CopperPolygon(
            net="GND",
            layer="GND",
            exterior_mm=((0.3, 0.3), (50.2, 0.3), (50.2, 19.4), (0.3, 19.4), (0.3, 0.3)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="VCC",
            exterior_mm=((0.3, 0.3), (50.2, 0.3), (50.2, 19.4), (0.3, 19.4), (0.3, 0.3)),
        ),
    ]
    # Include an unpoured PourRegion on Bottom Layer to verify zone fallback in thermal fill
    pours = [
        PourRegion(
            pour_id="POUR_BOT_GND",
            net="GND",
            layer="Bottom Layer",
            exterior_mm=((0.4, 0.4), (50.1, 0.4), (50.1, 19.3), (0.4, 19.3), (0.4, 0.4)),
        )
    ]
    components = [
        Component(
            "USB1", "c_usb", "Top Layer", 4.2, 9.85, footprint="u1", footprint_name="USB-SMD_AM180"
        ),
        Component(
            "P1", "c_p1", "Top Layer", 47.8, 9.85, footprint="u2", footprint_name="IDC-TH_10P-P2.54"
        ),
        Component(
            "U4",
            "c_u4",
            "Top Layer",
            14.06,
            4.57,
            angle_deg=90.0,
            footprint="u3",
            footprint_name="SOT-89-3L_L4.5-W2.5-P1.50",
            value="ME6211C33",
        ),
        Component(
            "U1",
            "c_u1",
            "Top Layer",
            24.0,
            10.0,
            footprint="u4",
            footprint_name="LQFP-48_L7.0-W7.0-P0.50",
            value="STM32F103CBT6",
        ),
        Component(
            "D1",
            "c_d1",
            "Top Layer",
            10.8,
            9.9,
            footprint="u5",
            footprint_name="SOT-23-6_L2.9-W1.6-P0.95",
            value="USBLC6-2SC6",
        ),
        Component(
            "D2",
            "c_d2",
            "Top Layer",
            38.3,
            10.7,
            footprint="u6",
            footprint_name="SOT-143_L2.9-W1.3-P1.92",
        ),
        Component(
            "D4",
            "c_d4",
            "Top Layer",
            39.0,
            3.05,
            footprint="u7",
            footprint_name="SOD-123_L2.8-W1.8",
            value="B5819W",
        ),
        Component(
            "LED1", "c_led", "Top Layer", 7.2, 2.0, footprint="u8", footprint_name="LED-SMD_0603"
        ),
    ]
    pads = [
        # USB1 Type-A blades + 2 Multi-Layer shield lugs
        Pad("USB1", "1", "USB_IN_+5V", "Top Layer", 5.55, 6.35, 3.20, 1.35),
        Pad("USB1", "2", "USB_DM", "Top Layer", 5.55, 8.85, 3.20, 1.35),
        Pad("USB1", "3", "USB_DP", "Top Layer", 5.55, 10.85, 3.20, 1.35),
        Pad("USB1", "4", "GND", "Top Layer", 5.55, 13.35, 3.20, 1.35),
        Pad("USB1", "5", "SHIELD", "Multi-Layer", 2.83, 3.65, 3.50, 1.50, drill_mm=0.90),
        Pad("USB1", "6", "SHIELD", "Multi-Layer", 2.83, 16.05, 3.50, 1.50, drill_mm=0.90),
        # U4 SOT-89-3L pads
        Pad("U4", "1", "GND", "Top Layer", 15.56, 5.93, 0.67, 1.58),
        Pad("U4", "2", "+3V3", "Top Layer", 14.05, 3.22, 1.90, 5.38),
        Pad("U4", "3", "+5V0", "Top Layer", 12.56, 5.93, 0.67, 1.58),
        # D1 (6 pads), D2 (4 pads), D4 (2 pads), LED1 (2 pads)
        *[
            Pad(
                "D1",
                str(i + 1),
                "SIG",
                "Top Layer",
                10.0 + (i % 3) * 0.95,
                9.2 + (i // 3) * 1.4,
                0.6,
                0.7,
            )
            for i in range(6)
        ],
        *[
            Pad(
                "D2",
                str(i + 1),
                "SIG",
                "Top Layer",
                37.8 + (i % 2) * 1.0,
                10.1 + (i // 2) * 1.2,
                0.6,
                0.7,
            )
            for i in range(4)
        ],
        Pad("D4", "1", "+5V0", "Top Layer", 38.2, 3.05, 0.9, 1.2),
        Pad("D4", "2", "OUT_5V", "Top Layer", 39.8, 3.05, 0.9, 1.2),
        Pad("LED1", "1", "+3V3", "Top Layer", 6.7, 2.0, 0.8, 0.8),
        Pad("LED1", "2", "LED_K", "Top Layer", 7.7, 2.0, 0.8, 0.8),
    ]
    # P1 10-pin 2.54mm THT IDC header
    for row in range(5):
        y_p = 4.76 + row * 2.54
        pads.append(
            Pad("P1", str(2 * row + 1), "SWD", "Multi-Layer", 46.54, y_p, 1.80, 1.80, drill_mm=1.10)
        )
        pads.append(
            Pad("P1", str(2 * row + 2), "GND", "Multi-Layer", 49.08, y_p, 1.80, 1.80, drill_mm=1.10)
        )
    # U1 LQFP-48 perimeter leads (9x9mm span)
    for side_idx in range(12):
        off = -2.75 + side_idx * 0.50
        pads.append(
            Pad(
                "U1",
                str(side_idx + 1),
                "+3V3" if side_idx == 0 else "IO",
                "Top Layer",
                28.25,
                10.0 + off,
                1.50,
                0.27,
            )
        )
        pads.append(Pad("U1", str(side_idx + 13), "IO", "Top Layer", 24.0 - off, 14.25, 0.27, 1.50))
        pads.append(
            Pad(
                "U1",
                str(side_idx + 25),
                "GND" if side_idx == 0 else "IO",
                "Top Layer",
                19.75,
                10.0 - off,
                1.50,
                0.27,
            )
        )
        pads.append(Pad("U1", str(side_idx + 37), "IO", "Top Layer", 24.0 + off, 5.75, 0.27, 1.50))

    vias = [
        Via("GND", x_v, y_v, 0.30, 0.55, "Top Layer", "Bottom Layer")
        for x_v in (6.0, 11.7, 16.8, 22.0, 26.0, 32.0, 40.0, 44.0)
        for y_v in (1.5, 10.0, 18.0)
    ] + [
        Via("+3V3", 18.8, 5.8, 0.30, 0.55, "Top Layer", "Bottom Layer"),
        Via("+5V0", 11.0, 7.1, 0.30, 0.55, "Top Layer", "Bottom Layer"),
    ]
    return BoardGeometry(
        name="CompactUsbProbe4L",
        stackup=stackup,
        nets={
            "USB_IN_+5V": NetInfo("USB_IN_+5V", is_power=True),
            "+5V0": NetInfo("+5V0", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
        },
        polygons=polygons,
        pours=pours,
        vias=vias,
        pads=pads,
        components=components,
        outline=outline,
    )


def _probe_2r_sources(ldo_w, mcu_w, **ldo_options):
    # Fixed synthetic legs keep the 2R and top-sink tests independent of
    # part recognition. Package names alone are insufficient to request Tj.
    return [
        dict(
            refdes="U4",
            dissipation_w=ldo_w,
            package_family="SOT-89",
            theta_jb_c_per_w=15.2,
            theta_jc_c_per_w=38.0,
            **ldo_options,
        ),
        dict(
            refdes="U1",
            dissipation_w=mcu_w,
            package_family="LQFP-48",
            theta_jb_c_per_w=26.0,
            theta_jc_c_per_w=15.0,
        ),
    ]


def test_compact_usb_probe_realistic_temps_mesh_convergence_and_energy_balance():
    board = _make_compact_usb_probe_board()

    # 1. Catalog role & passive-protection metadata
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}
    assert by_ref["D1"]["role"] == "esd_protection"
    assert by_ref["D1"]["is_passive_protection"] is True
    assert by_ref["D1"]["is_heat_candidate"] is False
    assert by_ref["D2"]["role"] == "esd_protection"
    assert by_ref["D2"]["is_passive_protection"] is True
    assert by_ref["D2"]["is_heat_candidate"] is False
    assert by_ref["LED1"]["role"] == "led" and by_ref["LED1"]["is_heat_candidate"] is False
    assert by_ref["D4"]["role"] == "power_diode" and by_ref["D4"]["is_heat_candidate"] is True
    assert by_ref["U1"]["role"] == "mcu" and by_ref["U1"]["is_heat_candidate"] is True
    assert by_ref["U4"]["role"] == "ldo" and by_ref["U4"]["is_heat_candidate"] is True
    assert by_ref["USB1"]["role"] == "connector" and by_ref["USB1"]["is_heat_candidate"] is False

    # 2. Normal 50 mA debug load (~27-32 C) across 1.0 / 0.5 / 0.25 mm
    grid_fn = _memoized_grid_fn(board)
    debug_devs = _probe_2r_sources(0.085, 0.099)
    debug_runs = [
        thermal_trial(
            board,
            dict(connector_cooling=True, devices=debug_devs, dx_mm=dx),
            grid_fn,
        )
        for dx in (1.0, 0.5, 0.25)
    ]
    for r in debug_runs:
        assert r["boundary_converged"] is True
        assert 27.0 <= r["peak_temp_c"] <= 32.0
        for dev in r["devices"]:
            assert 27.0 <= dev["junction_temp_c"] <= 32.5
            assert dev["heat_to_board_w"] + dev["heat_to_top_w"] == pytest.approx(
                dev["power_w"], abs=1e-4
            )
        assert r["heat_balance_error_w"] < 1e-4
        assert r["ambient_heat_w"] == pytest.approx(r["device_power_w"], abs=1e-4)

    # 3. Compare full 300 mA stress to the lighter load at each pitch.
    stress_devs = _probe_2r_sources(0.510, 0.150)
    stress_runs = [
        thermal_trial(
            board,
            dict(connector_cooling=True, devices=stress_devs, dx_mm=dx),
            grid_fn,
        )
        for dx in (1.0, 0.5, 0.25)
    ]
    u4_tbs = []
    u4_tjs = []
    u1_tjs = []
    for r, light in zip(stress_runs, debug_runs, strict=True):
        assert r["boundary_converged"] is True
        assert (
            light["peak_temp_c"]
            < r["peak_temp_c"]
            < max(d["junction_temp_c"] for d in r["devices"])
        )
        assert r["ambient_heat_w"] == pytest.approx(0.660, abs=1e-4)
        assert r["board_sink_heat_w"] > 0.15
        # Same exposed rim at both loads. The integrated film law and
        # thickness scaling are checked in test_thermal_operating_point.
        assert 0 < light["edge_heat_w"] < r["edge_heat_w"] < r["board_sink_heat_w"]
        assert r["heat_balance_error_w"] < 1e-4
        dmap = {d["refdes"]: d for d in r["devices"]}
        u4 = dmap["U4"]
        assert u4["junction_temp_c"] > u4["board_temp_c"]
        assert (
            abs(u4["junction_temp_c"] - u4["board_temp_c"] - u4["heat_to_board_w"] * u4["theta_jb"])
            < 1e-5
        )
        u4_tbs.append(dmap["U4"]["board_temp_c"])
        u4_tjs.append(dmap["U4"]["junction_temp_c"])
        u1_tjs.append(dmap["U1"]["junction_temp_c"])

    assert max(u4_tbs) - min(u4_tbs) < 2.2
    assert max(u4_tjs) - min(u4_tjs) < 2.2
    # The diagnostic 1 mm grid is wider than several contacts. Require
    # convergence on both refinements, rather than treating it as a reference.
    coarse_step, fine_step = (abs(a - b) for a, b in zip(u1_tjs, u1_tjs[1:], strict=False))
    assert coarse_step < 1.0
    assert fine_step < min(1.0, coarse_step)


def test_board_end_cooling_heatsink_unpoured_zones_and_mcpcb():
    board = _make_compact_usb_probe_board()
    grid_fn = _memoized_grid_fn(board)

    stress = dict(
        board_end_cooling=True,
        dx_mm=0.5,
        devices=_probe_2r_sources(0.510, 0.150),
    )
    base = thermal_trial(board, stress, grid_fn, stage="temperature")

    # Disabling board-end / connector / perimeter cooling raises whole-board & peak temperatures
    floating = thermal_trial(
        board, stress | dict(board_end_cooling=False), grid_fn, stage="temperature"
    )
    assert floating["board_sink_heat_w"] == 0.0 and floating["edge_heat_w"] == 0.0
    assert floating["peak_temp_c"] > base["peak_temp_c"] + 5.0
    assert floating["min_temp_c"] > base["min_temp_c"] + 5.0

    # Disabling copper (including unpoured Bottom Layer zone) or vias raises peak temperature
    no_cu = thermal_trial(board, stress | dict(copper=False), grid_fn, stage="temperature")
    no_vias = thermal_trial(board, stress | dict(vias=False), grid_fn, stage="temperature")
    assert no_cu["peak_temp_c"] > base["peak_temp_c"] + 20.0
    assert no_vias["peak_temp_c"] > base["peak_temp_c"]

    # Parallel top heatsink lowers BOTH Tj AND heat injected into the PCB (cooling Tb!)
    with_sink = thermal_trial(
        board,
        dict(
            board_end_cooling=True,
            dx_mm=0.5,
            devices=_probe_2r_sources(0.510, 0.150, heatsink_rth_c_per_w=10.0),
        ),
        grid_fn,
        stage="temperature",
    )
    u4_base = next(d for d in base["devices"] if d["refdes"] == "U4")
    u4_sink = next(d for d in with_sink["devices"] if d["refdes"] == "U4")
    assert u4_sink["junction_temp_c"] < u4_base["junction_temp_c"] - 6.0
    assert u4_sink["heat_to_board_w"] < u4_base["heat_to_board_w"] * 0.70
    assert with_sink["peak_temp_c"] < base["peak_temp_c"] - 4.0

    # Forced air at 1.5 m/s on a compact 50x20mm PCB strictly cools below natural convection
    forced = thermal_trial(
        board, stress | dict(convection="forced", airflow=1.5), grid_fn, stage="temperature"
    )
    assert forced["peak_temp_c"] < base["peak_temp_c"] - 2.0

    # High-k MCPCB / IMS dielectric stackup conducts heat better than FR-4 in thermal_trial
    ims_board = replace(
        board,
        stackup=[
            replace(layer, thermal_k_xy_w_per_mk=120.0, thermal_k_z_w_per_mk=25.0)
            if layer.kind == "dielectric"
            else layer
            for layer in board.stackup
        ],
    )
    ims_res = thermal_trial(
        ims_board, stress, _memoized_grid_fn(ims_board), stage="temperature"
    )
    assert ims_res["peak_temp_c"] < base["peak_temp_c"] - 3.0


def test_forced_air_adjustable_parameters_and_validation():
    board = _make_compact_usb_probe_board()
    grid_fn = _memoized_grid_fn(board)

    stress = dict(
        dx_mm=0.5,
        devices=[
            dict(refdes="U4", dissipation_w=0.510, package_family="SOT-89"),
            dict(refdes="U1", dissipation_w=0.150, package_family="LQFP-48"),
        ],
    )
    both = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_side="both"),
        grid_fn,
        stage="temperature",
    )
    top_only = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_side="top"),
        grid_fn,
        stage="temperature",
    )
    bot_only = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_side="bottom"),
        grid_fn,
        stage="temperature",
    )
    assert both["h_conv_top_w_per_m2k"] >= both["h_conv_bottom_w_per_m2k"]
    assert both["h_conv_top_w_per_m2k"] == pytest.approx(both["h_conv_bottom_w_per_m2k"], rel=0.05)
    assert top_only["h_conv_top_w_per_m2k"] > top_only["h_conv_bottom_w_per_m2k"] + 5.0
    assert bot_only["h_conv_bottom_w_per_m2k"] > bot_only["h_conv_top_w_per_m2k"] + 5.0
    assert both["peak_temp_c"] < top_only["peak_temp_c"]

    # Shorter flow length gives higher boundary-layer h and cooler peak temperature
    short_l = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_char_length_mm=10.0),
        grid_fn,
        stage="temperature",
    )
    long_l = thermal_trial(
        board,
        stress | dict(convection="forced", airflow=2.0, airflow_char_length_mm=200.0),
        grid_fn,
        stage="temperature",
    )
    assert short_l["h_conv_top_w_per_m2k"] > long_l["h_conv_top_w_per_m2k"]
    assert short_l["peak_temp_c"] < long_l["peak_temp_c"]

    # Explicit manual forced-air h overrides take effect directly
    custom_h = thermal_trial(
        board,
        stress
        | dict(
            convection="forced",
            airflow=1.5,
            h_conv_top_w_per_m2k=65.0,
            h_conv_bottom_w_per_m2k=25.0,
        ),
        grid_fn,
        stage="temperature",
    )
    assert custom_h["h_conv_top_w_per_m2k"] == pytest.approx(65.0, abs=0.05)
    assert custom_h["h_conv_bottom_w_per_m2k"] == pytest.approx(25.0, abs=0.05)
    assert custom_h["peak_temp_c"] < both["peak_temp_c"]

    # Invalid forced-air parameters raise ValueError
    for bad in (
        dict(convection="forced", airflow=1.5, airflow_side="left"),
        dict(convection="forced", airflow=1.5, airflow_char_length_mm=0.2),
        dict(convection="forced", airflow=1.5, h_conv_top_w_per_m2k=-5),
        dict(convection="forced", airflow=1.5, h_conv_bottom_w_per_m2k=5000),
    ):
        with pytest.raises(ValueError):
            thermal_trial(board, stress | bad, grid_fn, stage="temperature")


def test_thermal_ui_shares_pcb_viewport_eda_colorbar_and_controls():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "jlc-extension" / "iframe" / "src"
    th_canvas = (root / "js" / "thermal_canvas.js").read_text("utf-8")
    th_js = (root / "js" / "physics_thermal.js").read_text("utf-8")
    th_css = (root / "css" / "physics_thermal.css").read_text("utf-8")
    th_html = (root / "html" / "physics_thermal.html").read_text("utf-8")

    # Unified renderer & interaction pipeline (no separate PcbCanvasEngine.create())
    assert "PcbCanvasEngine.create(" not in th_canvas
    assert "getPcbCanvasEngine()" in th_canvas
    assert "bindPcbViewport(" in th_canvas
    assert "renderPcbViewport(" in th_canvas

    # EDA-styled right colorbar without dark purple-tinted rgba(24, 28, 36, ...) backdrop
    assert "rgba(24, 28, 36" not in th_css
    assert "background:var(--bg-dialog)" in th_css

    # Configurable forced-air & heatsink parameters + hover readout fields
    for dom_id in ("thForcedBar", "thAirSide", "thAirLen", "thHTop", "thHBot", "thEmissivity"):
        assert f'id="{dom_id}"' in th_html
    assert "试加 10 K/W" not in th_js
    assert "风冷 1.5 m/s" not in th_js
    assert "heatsink_fin_density_per_cm" in th_js
    assert "heatsink_conductivity_w_per_mk" in th_js
    assert "片密度" in th_canvas and "热导率" in th_canvas and "散热率" in th_canvas


def test_thermal_study_validation_and_cancellation_and_schema_parity():
    import threading

    from pydantic import ValidationError

    from eprjphys.mcp.schemas.power import PowerSolveRequest, PowerThermalSolveRequest
    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 0.5)
    payload = dict(devices=[dict(refdes="U1", dissipation_w=0.5)])

    # String "false" for small_board_convection must be rejected instead of coercing to True
    with pytest.raises(ValueError, match="small_board_convection"):
        thermal_trial(board, payload | {"small_board_convection": "false"}, lambda dx: grid)

    # Cancelled solver stops before mesh_check refinement iterations
    calls = 0
    cancel_evt = threading.Event()

    def _counting_grid(dx):
        nonlocal calls
        calls += 1
        g = BoardDiscretization(board, dx)
        if calls == 1:
            cancel_evt.set()
        return g

    tok = current_cancel.set(cancel_evt)
    try:
        with pytest.raises(SolverWorkerError):
            thermal_trial(board, payload | {"dx_mm": 1.0, "mesh_check": True}, _counting_grid)
    finally:
        current_cancel.reset(tok)
    assert calls == 1

    # MCP schema parity & validation
    req_alias = PowerThermalSolveRequest(
        board_path="board.epro2",
        airflow_m_per_s=2.5,
        small_board_convection=False,
    )
    assert req_alias.airflow == pytest.approx(2.5)
    assert req_alias.small_board_convection is False

    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", device_powers_w={"U1": -1.0})
    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", ambient_temp_c=500.0)
    with pytest.raises(ValidationError):
        PowerSolveRequest(board_path="board.epro2", airflow_m_per_s=120.0)


def test_worker_vs_in_process_coupled_thermal_parity(tmp_path, monkeypatch, demo_board_b64):
    """Worker-isolated coupled solve preserves forced convection, edge/connector BCs &
    health_level."""
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")

    with _serve(server) as (_, url):
        status, meta = _post_json(
            url + "/api/v1/inspect",
            dict(
                filename="board.epro2",
                content_base64=demo_board_b64,
            ),
        )
        assert status == 200, meta
        token = meta["board_token"]
        target_net = meta.get("default_net") or (meta.get("rails") or [{}])[0].get("net") or "+5V"

        common = dict(
            board_token=token,
            net=target_net,
            current_a=0.5,
            dx_mm=1.0,
            coupled=True,
            skip_board_audits=True,
            skip_return_path=True,
            force_refresh=True,
            device_thermal_overrides={
                "U1": {
                    "dissipation_w": 1.2,
                    "package_family": "LQFP-48",
                    "theta_jb_c_per_w": 26.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 45.0,
                }
            },
            thermal_env={
                "convection": "forced",
                "airflow_m_per_s": 3.0,
                "airflow_side": "top",
                "edge_cooling": False,
                "connector_cooling": False,
                "small_board_convection": True,
            },
        )
        st_in, res_in = _post_json(url + "/api/v1/analyze", {**common, "use_worker": False})
        assert st_in == 200, res_in
        st_wk, res_wk = _post_json(url + "/api/v1/analyze", {**common, "use_worker": True})
        assert st_wk == 200, res_wk

        assert res_wk["summary"]["worker_isolated"] is True
        assert res_in["summary"]["worker_isolated"] is False
        assert res_wk["summary"]["peak_temp_c"] == pytest.approx(
            res_in["summary"]["peak_temp_c"], abs=0.25
        )
        assert res_wk["summary"]["max_junction_temp_c"] == pytest.approx(
            res_in["summary"]["max_junction_temp_c"], abs=0.25
        )
        assert res_wk["summary"]["over_temp_devices"] == res_in["summary"]["over_temp_devices"] >= 1
        assert res_wk["summary"]["health_level"] == "error"
        assert res_wk["summary"]["coupled_converged"] is True
        assert res_wk["summary"]["thermal_runaway_risk"] is False

        # Also verify parity WITH solder_mask layers in board.stackup (no double-counted
        # coating Rth)
        # and verify board-level PHY_TEMP finding parity when peak_temp_c exceeds warning threshold.
        from eprjphys.core.ir import StackupLayer

        cached = server.board_cache.get(token)
        assert cached is not None
        orig_stackup = list(cached.board.stackup)
        coated_stackup = [
            StackupLayer(
                name="TopSolderMask",
                index=0,
                kind="solder_mask",
                thickness_m=0.05e-3,
                material="soldermask",
                thermal_k_z_w_per_mk=0.2,
            ),
            *[replace(layer, index=layer.index + 1) for layer in orig_stackup],
            StackupLayer(
                name="BottomSolderMask",
                index=len(orig_stackup) + 1,
                kind="solder_mask",
                thickness_m=0.05e-3,
                material="soldermask",
                thermal_k_z_w_per_mk=0.2,
            ),
        ]
        cached.board = replace(cached.board, stackup=coated_stackup)
        cached.geometry_hash = ""

        hot_req = {
            **common,
            "device_thermal_overrides": {
                "U1": {
                    "dissipation_w": 5.0,
                    "package_family": "LQFP-48",
                    "theta_jb_c_per_w": 26.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 45.0,
                }
            },
        }
        st_in2, res_in2 = _post_json(url + "/api/v1/analyze", {**hot_req, "use_worker": False})
        assert st_in2 == 200, res_in2
        st_wk2, res_wk2 = _post_json(url + "/api/v1/analyze", {**hot_req, "use_worker": True})
        assert st_wk2 == 200, res_wk2

        assert res_wk2["summary"]["peak_temp_c"] == pytest.approx(
            res_in2["summary"]["peak_temp_c"], abs=0.15
        )
        assert res_wk2["summary"]["max_junction_temp_c"] == pytest.approx(
            res_in2["summary"]["max_junction_temp_c"], abs=0.15
        )
        in_codes = {f.get("rule_code") for f in res_in2.get("findings") or ()}
        wk_codes = {f.get("rule_code") for f in res_wk2.get("findings") or ()}
        assert "PHY_TEMP" in in_codes and "PHY_TEMP" in wk_codes
        assert "PHY_DEVICE_TJ" in in_codes and "PHY_DEVICE_TJ" in wk_codes

        # Verify PHY_TEMP parity when custom temperature rule_overrides are active.
        override_req = {
            **hot_req,
            "rule_overrides": {
                "temp_warn_c": 40.0,
                "temp_error_c": 50.0,
                "temp_rise_warn_c": 15.0,
                "temp_rise_error_c": 25.0,
            },
        }
        st_in3, res_in3 = _post_json(url + "/api/v1/analyze", {**override_req, "use_worker": False})
        assert st_in3 == 200, res_in3
        st_wk3, res_wk3 = _post_json(url + "/api/v1/analyze", {**override_req, "use_worker": True})
        assert st_wk3 == 200, res_wk3

        in_temp = next(f for f in res_in3.get("findings") or () if f.get("rule_code") == "PHY_TEMP")
        wk_temp = next(f for f in res_wk3.get("findings") or () if f.get("rule_code") == "PHY_TEMP")
        assert in_temp["severity_level"] == wk_temp["severity_level"] == "error"
        assert in_temp["limit"] == wk_temp["limit"] == 50.0
        assert in_temp["unit"] == wk_temp["unit"] == "°C"
        assert in_temp["limit_text"] == wk_temp["limit_text"]
        assert "50" in wk_temp["limit_text"]
        assert wk_temp["measured"] == pytest.approx(in_temp["measured"], abs=0.15)


def test_shared_thermal_finding_builders_edge_cases():
    """Shared thermal builders handle None peak_temp_c, layer fallback, and custom thresholds."""
    from eprjphys.report.rule_catalog import RuleThresholds
    from eprjphys.server.bridge.findings import _build_temp_finding

    assert (
        _build_temp_finding(
            target_net="VDD",
            peak_temp_c=None,
            ambient_temp_c=25.0,
            thermal_runaway_risk=False,
            default_layer="TopLayer",
        )
        is None
    )

    thresholds = RuleThresholds(
        temp_warn_c=55.0,
        temp_error_c=75.0,
        temp_rise_warn_c=20.0,
        temp_rise_error_c=40.0,
    )
    finding = _build_temp_finding(
        target_net="VDD",
        peak_temp_c=50.0,
        ambient_temp_c=25.0,
        thermal_runaway_risk=False,
        hotspot_x_mm=10.0,
        hotspot_y_mm=12.0,
        hotspot_layer=None,
        default_layer="TopLayer",
        thresholds=thresholds,
    )
    assert finding is not None
    assert finding["layer"] == "TopLayer"
    assert finding["severity_level"] == "warn"
    assert finding["unit"] == "K"
    assert finding["measured"] == 25.0
    assert finding["limit"] == 20.0
    assert "55" in finding["limit_text"]


# ===========================================================================
# Source: test_thermal_fast_lane.py
# ===========================================================================


def _wait(scheduler, predicate):
    deadline = time.monotonic() + 10
    with scheduler.cv:
        while not predicate():
            assert time.monotonic() < deadline, scheduler.snapshot()
            scheduler.cv.wait(0.01)


@pytest.fixture
def bridge(tmp_path, monkeypatch, demo_board):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    custom_board = os.environ.get("FAST_LANE_BOARD")
    path = Path(custom_board) if custom_board else demo_board_path()
    board = load_board(path) if custom_board else demo_board
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    server.scheduler.capacity = 2
    entry = CachedBoardEntry("test", path.name, board, draft_power_intent_from_board(board))
    server.board_cache.put(entry)

    def post(route, **data):
        conn = HTTPConnection(*server.server_address[:2], timeout=120)
        try:
            body = json.dumps(dict(board_token=entry.board_token, **data))
            headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": "panel"}
            conn.request("POST", "/api/v1/" + route, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    with _serve(server):
        yield server.scheduler, post


def test_eleven_http_jobs(bridge, monkeypatch):
    """Saturate solve admission before submitting the real, uncached thermal POST."""
    scheduler, post = bridge
    duration = float(os.environ.get("FAST_LANE_SWEEP_SECONDS", "0.12"))
    ref = os.environ.get("FAST_LANE_DEVICE", "U1")
    params = dict(devices=[dict(refdes=ref, dissipation_w=0.15)], force_refresh=True)
    start = time.perf_counter()
    status, reference = post("board/thermal", **params)
    solo = time.perf_counter() - start
    assert status == 200, reference
    release = Event()
    starts = []
    original = scheduler.on_job_start

    def record(job):
        if job.label == "thermal":
            starts.append((job.started - job.created, len(scheduler.waiting)))
        original(job)

    def sweep(board, action, *, intent, config):
        assert release.wait(10)
        time.sleep(duration)
        return {"ok": True, "index": config["index"]}

    monkeypatch.setattr(scheduler, "on_job_start", record)
    monkeypatch.setattr("eprjphys.pipeline.run_integrity", sweep)
    with ThreadPoolExecutor(11) as pool:
        try:
            heavy = [
                pool.submit(post, "integrity", action="crosstalk", config={"index": i})
                for i in range(10)
            ]
            _wait(scheduler, lambda: len(scheduler.active) + len(scheduler.waiting) == 10)
            start = time.perf_counter()
            quick = pool.submit(post, "board/thermal", **params)
            _wait(scheduler, lambda: starts or any(j.label == "thermal" for j in scheduler.waiting))
        finally:
            release.set()
        status, thermal = quick.result(timeout=115)
        latency = time.perf_counter() - start
        assert status == 200, thermal
        assert thermal["peak_temp_c"] == pytest.approx(reference["peak_temp_c"])
        for i, future in enumerate(heavy):
            status, result = future.result(timeout=115)
            assert status == 200 and result["index"] == i
    assert not scheduler.snapshot()["items"]
    wait, pending = starts[0]
    print(
        f"11/11 solo={solo:.4f}s queue={wait:.4f}s http={latency:.4f}s "
        f"all={time.perf_counter() - start:.4f}s pending_at_thermal_start={pending}"
    )
    assert pending >= 8


def test_http_replaces_only_queued_same_view(bridge, monkeypatch):
    scheduler, post = bridge
    release = Event()
    seen = []

    def trial(board, data, *args, **kwargs):
        assert "priority" not in data and "supersede_key" not in data
        seen.append(data["watts"])
        assert release.wait(10)
        return {"watts": data["watts"]}

    monkeypatch.setattr("eprjphys.server.thermal_study.cached_thermal_trial", trial)

    def request(watts, stage="temperature", priority="interactive"):
        return post(
            "board/thermal", supersede_key="view", stage=stage, priority=priority, watts=watts
        )

    with ThreadPoolExecutor(4) as pool:
        try:
            running = pool.submit(request, 1)
            _wait(scheduler, lambda: seen == [1])
            old = pool.submit(request, 2)
            _wait(scheduler, lambda: len(scheduler.waiting) == 1)
            second_stage = pool.submit(request, 3, "resistance", "normal")
            _wait(scheduler, lambda: len(scheduler.waiting) == 2)
            newest = pool.submit(request, 4)
            status, body = old.result(timeout=3)
            assert status == 409 and body["error_code"] == "CANCELLED"
            assert seen == [1]
        finally:
            release.set()
        for future, watts in ((running, 1), (second_stage, 3), (newest, 4)):
            status, result = future.result(timeout=5)
            assert status == 200 and result["watts"] == watts
    assert seen == [1, 4, 3]
    assert not scheduler.snapshot()["items"]


def test_distinct_boards_clients_views_vaults_and_unkeyed_requests():
    scheduler = Scheduler(capacity=2)
    release = Event()

    def submit(index, board="a", key="view", client="panel", vault=bytes(32)):
        with vault_key_scope(vault):
            return scheduler.run(
                client,
                "thermal",
                lambda: index,
                payload=dict(board_token=board, supersede_key=key),
            )

    with ThreadPoolExecutor(10) as pool:
        try:
            blocker = pool.submit(scheduler.run, "x", "thermal", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            jobs = [
                pool.submit(submit, 1),
                pool.submit(submit, 2, board="b"),
                pool.submit(submit, 3, key="other"),
                pool.submit(submit, 4, client="other"),
                pool.submit(submit, 5, vault=bytes(range(32))),
                pool.submit(submit, 6, key=None),
                pool.submit(submit, 7, key=None),
            ]
            _wait(scheduler, lambda: len(scheduler.waiting) == 7)
            latest = pool.submit(submit, 8)
            with pytest.raises(JobRejectedError, match="CANCELLED"):
                jobs[0].result(timeout=3)
        finally:
            release.set()
        assert blocker.result(timeout=5)
        assert [f.result(timeout=5) for f in jobs[1:] + [latest]] == list(range(2, 9))


@pytest.mark.parametrize(
    "options",
    [
        {"priority": "bulk"},
        {"priority": "normal"},
        {"batch": True},
        {"mesh_check": True},
        {"dx_mm": 0.25},
        {"joule": True},
        {"adaptive": True},
    ],
)
def test_heavy_trials_cannot_take_reserved_slot_or_supersede(options):
    scheduler = Scheduler(capacity=1)
    release = Event()
    payload = dict(board_token="a", supersede_key="view", priority="interactive") | options
    with ThreadPoolExecutor(4) as pool:
        try:
            busy = pool.submit(scheduler.run, "panel", "integrity", release.wait, "interactive")
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            jobs = [
                pool.submit(scheduler.run, "panel", "thermal", lambda: 1, payload=payload)
                for _ in range(2)
            ]
            _wait(scheduler, lambda: len(scheduler.waiting) == 2)
            assert all(
                j.resource == "solve" and not j.cancelled.is_set() for j in scheduler.waiting
            )
            quick = pool.submit(scheduler.run, "panel", "thermal", lambda: 42)
            assert quick.result(timeout=3) == 42
        finally:
            release.set()
        assert busy.result() and all(f.result() == 1 for f in jobs)


def test_write_barrier_and_background_progress_during_fast_burst():
    scheduler = Scheduler(capacity=1)
    release, write, fast, background = Event(), Event(), Event(), Event()
    with ThreadPoolExecutor(12) as pool:
        try:
            first = pool.submit(scheduler.run, "panel", "thermal", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            barrier = pool.submit(scheduler.run, "b", "update", write.wait, "write")
            _wait(scheduler, lambda: len(scheduler.waiting) == 1)
            burst = [pool.submit(scheduler.run, "panel", "thermal", fast.wait) for _ in range(8)]
            _wait(scheduler, lambda: len(scheduler.waiting) == 9)
            release.set()
            _wait(scheduler, lambda: scheduler.running and scheduler.running.lane == "write")
            assert len(scheduler.active) == 1
            write.set()
            _wait(scheduler, lambda: len(scheduler.waiting) == 7)
            bulk = pool.submit(scheduler.run, "b", "integrity", background.set)
            assert background.wait(3)
            assert not any(f.done() for f in burst)
        finally:
            release.set()
            write.set()
            fast.set()
        assert first.result() and barrier.result() and all(f.result() for f in burst)
        bulk.result()
    assert not scheduler.snapshot()["items"]


def test_numeric_limits_and_context_restoration(monkeypatch):
    scheduler = Scheduler(capacity=2)
    runner = TerminableSolverRunner()
    budget = compute_performance_budget()
    names = ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "BLIS_NUM_THREADS")
    for name in names:
        monkeypatch.setenv(name, "128")
    inherited = dict(os.environ)
    inherited["MKL_NUM_THREADS"] = "1"
    configure_daemon_blas_env(inherited, max_threads=2)
    assert inherited["MKL_NUM_THREADS"] == "1"
    assert all(int(inherited[name]) <= 2 for name in names)
    release = Event()

    def blas():
        return [p["num_threads"] for p in threadpool_info() if p["user_api"] == "blas"]

    def fast():
        assert active_solve_count.get()() == 2
        assert all(n == 1 for n in blas())
        env = runner._build_env()
        assert all(env[name] == "1" for name in names)
        env = runner._build_env(performance_budget=budget)
        assert all(int(env[name]) <= max(1, budget.cpu_threads // 2) for name in names)
        raise RuntimeError("trial failed")

    with threadpool_limits(3, user_api="blas"), ThreadPoolExecutor(1) as pool:
        before = blas()
        try:
            heavy = pool.submit(scheduler.run, "b", "integrity", release.wait)
            _wait(scheduler, lambda: len(scheduler.active) == 1)
            with pytest.raises(RuntimeError, match="trial failed"):
                scheduler.run("panel", "thermal", fast)
            assert blas() == before
            assert active_solve_count.get() is None
            assert all(os.environ[name] == "128" for name in names)
        finally:
            release.set()
        assert heavy.result()


def test_maximum_performance_load_reserves_a_physical_permit(bridge):
    scheduler, _ = bridge
    scheduler.capacity = MAX_SOLVE_SLOTS
    limits = scheduler.limits()
    assert limits["fast"] == 1 and limits["performance"] == MAX_SOLVE_SLOTS - 1
    release = Event()

    def heavy():
        with performance_budget_scope(True):
            return scheduler.run("b", "gnd_return_scan", release.wait, "interactive")

    with ThreadPoolExecutor(MAX_SOLVE_SLOTS + 1) as pool:
        try:
            pending = [pool.submit(heavy) for _ in range(MAX_SOLVE_SLOTS)]
            _wait(
                scheduler,
                lambda: (
                    len(scheduler.waiting) == 1 and len(scheduler.active) == MAX_SOLVE_SLOTS - 1
                ),
            )
            preview = pool.submit(
                scheduler.run,
                "panel",
                "thermal",
                lambda: active_solve_count.get()(),
                payload={"stage": "temperature", "priority": "interactive"},
            )
            assert preview.result(timeout=3) == MAX_SOLVE_SLOTS
            assert all(not f.done() for f in pending)
        finally:
            release.set()
        assert all(f.result() for f in pending)


# ===========================================================================
# Source: test_thermal_load_inputs.py
# ===========================================================================


def _board(attrs=None):
    parts = {
        "U139": ("RK3588", "BGA-1521", ("3V3", "1V8", "GND")),
        "U1": ("STM32F103C8T6", "LQFP-48", ("3V3", "GND")),
        "U2": ("AMS1117-3.3", "SOT-223", ("5V", "3V3", "GND")),
        "FB1": ("BLM18AG601SN1D", "L0603", ("5V", "FILTERED")),
        "Q1": ("TMG60N04DF", "DFN-3x3", ("5V", "LOAD", "PWM")),
        "Q3": ("TMG60N04DF", "DFN-3x3", ("5V", "LOAD", "PWM")),
        "R1": ("5mΩ", "R2512", ("LOAD", "HEATER")),
        "U3": ("MP1907A", "QFN-10", ("5V", "GND", "PWM")),
    }
    components, pads = [], []
    for x, (ref, (value, fp, pins)) in enumerate(parts.items()):
        components.append(
            Component(
                ref,
                ref,
                "Top",
                x,
                1,
                value=value,
                footprint_name=fp,
                attributes=device_attributes((attrs or {}).get(ref, {})),
            )
        )
        for y, net in enumerate(pins):
            pads.append(Pad(ref, str(y + 1), net, "Top", x, y, 0.5, 0.5))
    return BoardGeometry(
        name="power-load-regression",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        components=components,
        pads=pads,
        nets={p.net: NetInfo(p.net, is_ground=p.net == "GND") for p in pads},
    )


def _catalog(board, **kwargs):
    return {c["ref"]: c for c in thermal_catalog(board, **kwargs)["components"]}


def _chosen(catalog):
    return {
        ref: row["estimated_dissipation_w"]
        for ref, row in catalog.items()
        if row["auto_enable_heat"]
    }


def _power(board, ref, **kwargs):
    raw = {"refdes": ref, **kwargs}
    devices = _devices(board, [raw])
    resolved = _apply_operating_point(devices, {ref: raw}, _component_catalog_index(board))
    return resolved[0].dissipation_w


def test_same_example_on_import_with_or_without_intent_and_pinout(demo_board):
    path = demo_board_path()
    board = demo_board
    builtin = load_power_intent(path.with_name("power-intent.yaml"))
    assert builtin.get_rail("3V3").stress_current_a == 0.5
    plan = resolve_precheck(
        builtin.get_rail("3V3"),
        voltage_v=3.3,
        current_a=None,
        sink_currents=None,
        sink_weights=None,
        temp_c=25,
    )
    assert plan.operating_current_a is None
    assert plan.excitation_a == plan.stress_current_a == 0.5
    assert plan.result(None, coupled=True)["thermal_basis"] == "copper_stress"
    assert _power(board, "U1", operating_current_a=0.004) == pytest.approx(0.0132)
    for pinout in (None, _resolve_pinout_for_board(board, source_path=path)):
        draft = draft_power_intent_from_board(board, pinout=pinout)
        for intent in (None, builtin, draft):
            rows = _catalog(board, intent=intent, pinout=pinout)
            assert _chosen(rows) == pytest.approx({"U1": 3.3 * 0.004, "LDO1": 0.007})
            for ref in ("U1", "LDO1"):
                assert rows[ref]["power_source"] == "assumed_scenario"
                assert "4 mA" in rows[ref]["power_basis"]
    builtin.get_rail("3V3").max_current_a = 8
    assert builtin.get_rail("3V3").stress_current_a is None
    assert _chosen(_catalog(board, intent=builtin)) == pytest.approx({"U1": 0.0132, "LDO1": 0.007})
    # A different assembly must never inherit the example's teaching point,
    # and instead falls back to unconfirmed typical active priors.
    changed = [
        replace(c, footprint_name="new footprint") if c.refdes == "U1" else c
        for c in board.components
    ]
    changed_rows = _catalog(replace(board, components=changed))
    assert _chosen(changed_rows) == pytest.approx({"U1": 0.0957, "LDO1": 0.0495}, rel=0.05)
    assert "4 mA" not in (changed_rows["U1"]["power_basis"] or "")
    assert changed_rows["U1"].get("power_confirmed") is False


def test_no_stress_rating_topology_or_legacy_guesses_become_heat():
    board = _board({"U1": {"Supply Current": "500 mA", "Rated Power": "2 W"}})
    legacy = {
        "method": "auto_power_v1",
        "load_provenance": {"U1.3V3": {"current_a": {"source": "board_attribute", "value": 0.5}}},
        "device_dissipation_w": {"U139": 2, "Q1": 5, "FB1": 0.5, "U2": 0.85},
        "device_power_basis": {
            "U139": "converter_est_loss: 12%",
            "Q1": "load_power: 5V*1A",
            "FB1": "converter_est_loss: 12%",
            "U2": "ldo_est_loss: 0.5A",
        },
    }
    intent = PowerIntent(
        rails=[
            PowerRailIntent(
                "3V3",
                3.3,
                max_current_a=0.5,
                supply_limit_a=3,
                suggested_current_a=0.2,
                sink_currents={"U1": 1},
                load_limits_a={"U1": 2},
                source_refs=["U2"],
                field_provenance={"max_current_a": {"purpose": "copper_stress", "value": 0.5}},
            )
        ],
        loads=[LoadGroupIntent("U1", "3V3", 0.5)],
        devices=[DevicePowerIntent("U2", dissipation_w=0.85, power_source="power_tree_derived")],
        analysis={"inference": legacy},
    )
    assert not intent.device_powers_dict()
    for draft in (None, intent):
        rows = _catalog(board, intent=draft)
        chosen = _chosen(rows)
        # Stress currents, max ratings, and legacy converter_est_loss must never become heat;
        # pass-through FETs, ferrites, and shunts remain unestimated without explicit current.
        for ref in ("FB1", "Q1", "Q3", "R1"):
            assert ref not in chosen
            assert rows[ref]["estimated_dissipation_w"] is None
        assert 0.05 <= chosen["U1"] <= 0.15  # STM32F103 active prior, never 0.5A*3.3V=1.65W or 2W
        assert chosen["U139"] >= 3.0  # RK3588 multi-watt SoC prior >> STM32F103
        assert "converter_est_loss" not in (rows["U139"]["power_basis"] or "")
        assert rows["U1"].get("power_confirmed") is False
        assert rows["U139"].get("power_confirmed") is False
        assert rows["U139"]["operating_voltage_v"] is None
        assert rows["FB1"]["current_model"] == "resistive"
        assert rows["FB1"]["resistance_ohm"] is None
        assert rows["U2"]["estimated_dissipation_w"] != pytest.approx(0.85)


def test_selected_power_including_zero_overrides_load_and_retains_provenance():
    board = _board({"U1": {"Actual Dissipation W": "10 mW"}, "U139": {"实际功耗": "3 W"}})
    assert _chosen(_catalog(board)) == pytest.approx({"U1": 0.01, "U139": 3})
    intent = PowerIntent(
        loads=[LoadGroupIntent("U1", "3V3", 0.5)],
        devices=[
            DevicePowerIntent("U1", 0, confirmed=True),
            DevicePowerIntent(
                "U139",
                2.5,
                confirmed=True,
                power_source="circuit_derived",
                power_basis="actual load",
            ),
            DevicePowerIntent("Q1", 0.4),  # hand-written intent
            DevicePowerIntent(
                "Q3", 1, estimated_dissipation_w=1, power_source="power_tree_derived"
            ),
        ],
    )
    rows = _catalog(board, intent=intent)
    assert _chosen(rows) == intent.device_powers_dict() == {"U139": 2.5, "Q1": 0.4}
    assert rows["U1"]["estimated_dissipation_w"] == 0
    assert rows["U1"]["needs_power_input"] is False
    assert rows["U139"]["power_source"] == "circuit_derived"
    assert rows["U139"]["power_basis"] == "actual load"
    assert rows["Q1"]["power_source"] == "user_manual"


def test_legacy_bulk_confirmed_estimates_and_source_only_in_field_provenance():
    board = _board()
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U2",
                0.85,
                estimated_dissipation_w=0.85,
                power_source="power_tree_derived",
                confirmed=True,
            ),
            DevicePowerIntent(
                "U139",
                0.2975,
                field_provenance={"dissipation_w": {"source": "power_tree_derived"}},
            ),
            DevicePowerIntent(
                "Q1",
                0.001,
                field_provenance={"estimated_dissipation_w": {"source": "heuristic_default"}},
            ),
            DevicePowerIntent(
                "Q3",
                0.001,
                estimated_dissipation_w=0.001,
                power_source="measured",
                confirmed=True,
            ),
        ]
    )
    assert intent.device_powers_dict() == _chosen(_catalog(board, intent=intent)) == {"Q3": 0.001}
    # The panel explicitly adopts a suggestion by preserving source and basis,
    # and removing its preview value. Editing the preview is a manual override.
    intent.devices[0].estimated_dissipation_w = None
    intent.devices[1].estimated_dissipation_w = 0.2975
    intent.devices[1].dissipation_w = 2
    rows = _catalog(board, intent=intent)
    assert _chosen(rows) == {"U2": 0.85, "U139": 2, "Q3": 0.001}
    assert rows["U2"]["power_source"] == "power_tree_derived"
    assert rows["U139"]["power_source"] == "user_manual"


def test_reopening_unconfirmed_draft_does_not_convert_estimates_to_real_loads(
    tmp_path, demo_board
):
    board = demo_board
    draft = draft_power_intent_from_board(board)
    assert draft.loads and draft.devices
    path = tmp_path / "power-intent.yaml"
    dump_power_intent(draft, path)
    restored = load_power_intent(path)
    assert not restored.device_powers_dict()
    assert not any(restored.is_operating_load(load) for load in restored.loads)
    assert _chosen(_catalog(board, intent=restored)) == pytest.approx({"U1": 0.0132, "LDO1": 0.007})


def test_current_converts_to_self_heat_only():
    board = _board(
        {
            "U1": {"Operating Current A": "10 mA"},
            "U139": {"Actual Current A": "100 mA max"},
            "Q1": {"Rds(on)": "20mΩ", "实际工作电流": "2 A"},
            "FB1": {"DCR": "100mΩ", "Actual Current": "0.1 A"},
        }
    )
    assert _chosen(_catalog(board)) == pytest.approx({"U1": 0.033, "Q1": 0.08, "FB1": 0.001})
    assert _power(board, "U1", operating_current_a=0.01) == pytest.approx(0.033)
    assert _power(board, "U139", operating_current_a=1, operating_voltage_v=1.8) == 1.8
    assert _power(board, "U139", dissipation_w=5) == 5
    assert _power(board, "U2", output_current_a=0.1) == pytest.approx(1.7 * 0.1 + 5 * 0.005)
    assert _power(board, "U2", operating_current_a=0) == pytest.approx(5 * 0.005)
    assert _power(
        board,
        "Q3",
        operating_current_a=2,
        resistance_ohm=0.025,
        operating_voltage_v=5,
        dissipation_w=0.1,
    ) == pytest.approx(0.1)
    with pytest.raises(ValueError, match="不一致"):
        _power(board, "Q3", operating_current_a=2, resistance_ohm=0.025, dissipation_w=10)
    with pytest.raises(ValueError, match="工作电压"):
        _power(board, "U139", operating_current_a=1)
    with pytest.raises(ValueError, match="电阻"):
        _power(_board(), "FB1", operating_current_a=1)
    with pytest.raises(ValueError, match="自身损耗"):
        _power(board, "U3", operating_current_a=1, operating_voltage_v=5)
    with pytest.raises(ValueError, match="只能填一种"):
        _power(board, "U2", output_current_a=1, operating_current_a=1)
    for value in (-1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            _power(board, "U1", operating_current_a=value)
    explicit = _board({"U139": {"Operating Voltage V": "900mV", "Operating Current A": "2 A"}})
    assert _chosen(_catalog(explicit)) == pytest.approx({"U139": 1.8})


def test_only_actual_connected_load_currents_are_combined():
    intent = PowerIntent(
        loads=[
            LoadGroupIntent("U139", "3V3", 0.1, confirmed=True),
            LoadGroupIntent("U139", "1V8", 0.2, confirmed=True),
            LoadGroupIntent("U139", "5V", 1, confirmed=True),  # wrong board
            LoadGroupIntent("Q1", "5V", 1, confirmed=True),
            LoadGroupIntent("FB1", "5V", 1, confirmed=True),
            LoadGroupIntent("U2", "5V", 1, confirmed=True),
            LoadGroupIntent("U1", "3V3", 0.1),  # automatic suggestion
        ],
        analysis={"inference": {"method": "auto_power_v1"}},
    )
    assert _chosen(_catalog(_board(), intent=intent)) == pytest.approx({"U139": 0.69})


def test_ldo_requires_output_current_and_uses_declared_quiescent_current():
    board = _board({"U2": {"Operating Current": "5 mA", "Supply Current": "0.5 A"}})
    rows = _catalog(board)
    # Neither ambiguous 'Operating Current' nor 'Supply Current' rating on an LDO
    # may be promoted to an explicit confirmed/board-derived selection (0.85 W).
    assert rows["U2"]["power_source"] not in {"board_attribute", "circuit_derived", "user_manual"}
    assert rows["U2"]["estimated_dissipation_w"] != pytest.approx(1.7 * 0.5)
    assert rows["U2"].get("power_confirmed") is False
    board = _board({"U2": {"实际输出电流": "10 mA", "Iq": "1 mA"}})
    assert _chosen(_catalog(board)) == pytest.approx({"U2": 0.022})
    assert _power(board, "U2", dissipation_w=None, operating_current_a=0.01) == pytest.approx(0.022)


def test_typed_power_chain_conserves_input_across_link_ldo_and_terminal_load():
    tree = SimpleNamespace(
        models={},
        series_links=[
            dict(refdes="FB1", input_net="5V", output_net="RAW", resistance_ohm=0.2, diode=None)
        ],
        regulators=[
            dict(
                refdes="U2",
                input_net="RAW",
                output_net="3V3",
                voltage_v=3.3,
                kind="ldo",
                quiescent_current_a=0.005,
            )
        ],
        loads=[dict(refdes="U1", net="3V3", current_a=0.1)],
    )
    heat, basis = _compute_device_dissipations(
        tree,
        ["5V", "RAW", "3V3"],
        {"5V": 5, "RAW": 5, "3V3": 3.3},
        {"RAW": {"U2": 0.105}, "3V3": {"U1": 0.1}},
    )
    assert heat["U1"] == pytest.approx(0.33)
    assert heat["FB1"] == pytest.approx(0.105**2 * 0.2)
    assert basis["U2"].startswith("ldo_loss:")
    assert sum(heat.values()) == pytest.approx(5 * 0.105)


@pytest.mark.parametrize("dcr", [0.045, 0.75])
def test_efficiency_budget_is_spent_once_including_coil_and_duplicate_sink_roles(dcr):
    # The same physical stage occurs both in a typed topology and as a sink
    # in a flattened power path. Neither U2 nor its coil consumes Vout*Iout.
    tree = SimpleNamespace(
        models={},
        series_links=[dict(refdes="L1", input_net="SW", output_net="3V3", resistance_ohm=dcr)],
        regulators=[
            dict(
                refdes="U2",
                input_net="12V",
                output_net="3V3",
                voltage_v=3.3,
                kind="switcher",
                efficiency_pct=90.0,
                quiescent_current_a=0.003,
                phases=[dict(refdes="L1", resistance_ohm=dcr)],
            )
        ],
        loads=[
            dict(refdes="U1", net="3V3", current_a=2.0),
            dict(refdes="U2", net="12V", current_a=0.614),
            dict(refdes="L1", net="3V3", current_a=2.0),
        ],
    )
    heat, basis = _compute_device_dissipations(
        tree,
        ["12V", "SW", "3V3"],
        {"12V": 12, "SW": 3.3, "3V3": 3.3},
        {"3V3": {"U1": 2}},
    )
    assert sum(heat.values()) == pytest.approx(3.3 * 2 / 0.9 + 12 * 0.003)
    assert heat["U1"] == pytest.approx(6.6)
    assert basis["U2"].startswith("switcher_loss:")
    if dcr == 0.045:
        assert heat["L1"] == pytest.approx(4 * dcr)
        assert "Pcoil" in basis["U2"]
    else:
        # This DCR is inconsistent with the efficiency. Use the stage total
        # alone instead of assigning more heat than the available input.
        assert "L1" not in heat and "inconsistent" in basis["U2"]


# ===========================================================================
# Source: test_thermal_operating_point.py
# ===========================================================================


def _run(board, ref="LDO1", family="SOT-23-5", **kwargs):
    device = dict(refdes=ref, package_family=family)
    device.update(kwargs.pop("overrides", {}))
    if "output_current_a" not in device and "operating_current_a" not in device:
        device.setdefault("dissipation_w", 1.0)
    return thermal_trial(
        board,
        dict(dx_mm=0.5, devices=[device], **kwargs),
        _memoized_grid_fn(board, max_grid_cells=1_000_000),
    )


def test_demo_mesh_history_and_independent_limits(demo_board):
    # A deliberately hot, synthetic 2R fixture tests the independent limit
    # flags. The real demo package only publishes theta_JA.
    trial = _run(
        demo_board,
        mesh_check=True,
        overrides=dict(
            theta_jb_c_per_w=42,
            theta_jc_c_per_w=70,
            tj_max_c=110,
        ),
    )
    assert trial["board_sink_heat_w"] == 0 < trial["edge_heat_w"]
    history = trial["mesh_history"]
    assert len(history) >= 3
    assert trial["mesh_reference_mm"] == history[-1]["dx_mm"] < 0.25
    assert trial["mesh_delta_c"] == history[-1]["step_delta_c"]
    assert trial["mesh_converged"] == all(
        h["step_delta_c"] <= trial["mesh_tolerance_c"] for h in history[-2:]
    )
    assert all(h["heat_balance_error_w"] < 1e-6 for h in history)
    row = trial["devices"][0]
    assert row["mesh_reference_temp_c"] == history[-1]["max_junction_temp_c"]
    assert row["tj_max_c"] < row["mesh_reference_temp_c"]
    for reason in ("0.6 W", "0.5 A", "超过设定温限"):
        assert any(reason in flag for flag in row["rating_violations"])
    assert trial["heat_balance_error_w"] < 1e-6


def test_demo_pad_only_and_thermal_source(demo_board):
    result = _run(demo_board, overrides=dict(pad_heat_only=True, dissipation_w=0.51))
    row = result["devices"][0]
    assert row["thermal_source"] == "pad_flux" and row["pad_heat_only"]
    assert row["junction_temp_c"] is row["margin_c"] is row["tj_max_c"] is None
    assert row["estimated_iout_a"] is None
    assert 0 < result["bottom_rayleigh"] < 1e6
    assert any("外推" in s for s in row["review_reasons"])
    assert row["heat_to_board_w"] == pytest.approx(0.51)
    assert result["ambient_heat_w"] == pytest.approx(0.51, abs=1e-6)
    with pytest.raises(ValueError, match="焊盘入板功率"):
        _run(demo_board, overrides=dict(pad_heat_only=True, theta_jb_c_per_w=15))
    values = dict(theta_jb_c_per_w=25, theta_jc_c_per_w=70)
    missing = _run(demo_board, overrides=values)["devices"][0]
    assert any("缺少标定" in r for r in missing["review_reasons"])
    given = _run(
        demo_board, overrides=dict(values, thermal_model_source="  fixture A  ")
    )["devices"][0]
    assert given["thermal_model_source"] == "fixture A"
    assert given["junction_temp_c"] == pytest.approx(missing["junction_temp_c"])


def test_demo_ldo_current_and_specified_connector(demo_board):
    trial = _run(
        demo_board,
        overrides=dict(output_current_a=0.5),
        connector_cooling=True,
        connector_conductance_w_per_k={"USB1": 0.01},
    )
    assert trial["board_sink_heat_w"] > 0
    assert trial["devices"][0]["power_w"] == pytest.approx((5 - 3.3) * 0.5 + 5 * 40e-6)
    assert trial["devices"][0]["power_source"] == "circuit_derived"
    assert trial["devices"][0]["user_manual_fields"] == []
    assert "0.5 A" in trial["devices"][0]["power_basis"]


def test_ldo_current_is_checked_even_on_pad_flux(demo_board):
    row = _run(demo_board, overrides=dict(operating_current_a=0.6, pad_heat_only=True))[
        "devices"
    ][0]
    assert row["estimated_iout_a"] is None
    assert row["operating_current_a"] == 0.6
    assert row["power_w"] == pytest.approx(1.0202)
    assert any("额定输出电流" in s for s in row["rating_violations"])


def test_demo_stm32_grade_limit_cannot_be_raised(demo_board):
    trial = _run(demo_board, "U1", "LQFP-48", overrides=dict(dissipation_w=0.1, tj_max_c=200))
    row = trial["devices"][0]
    assert row["tj_max_c"] == 105
    assert row["junction_temp_c"] is row["margin_c"] is None
    assert trial["lowest_tj_margin_c"] is None and not row["derating_curve"]


@pytest.mark.parametrize("thickness_mm", [1.6, 0.1, 0.05])
def test_horizontal_rim_uses_physical_area_and_adjacent_air(thickness_mm):
    import numpy as np

    from eprjphys.solvers.thermal_25d import (
        CachedThermalModel,
        ThermalLayerSpec,
        ThermalMaterialProps,
        pcb_natural_convection_h,
    )

    x = np.arange(4) + 0.5
    edge = np.zeros((4, 4))
    edge[:, [0, -1]] += 0.001
    edge[[0, -1], :] += 0.001
    m = CachedThermalModel.from_specs(
        [ThermalLayerSpec("top", 18e-6, np.ones_like(edge), 0)],
        x,
        x,
        1.0,
        1.0,
        ambient_temp_c=25,
        materials=ThermalMaterialProps(
            use_temp_dependent_convection=True,
            small_board_convection=True,
            include_radiation=False,
            convection_char_length_m=0.001,
        ),
        default_board_thickness_mm=thickness_mm,
        edge_perimeter_m=edge,
    )
    r = m.solve_with_joule(
        joule_power_map_w=np.full((1, 4, 4), 1e-4), rad_tol_c=1e-7, rad_max_iter=80
    )
    dt = r.temperature_c[0] - 25
    r_sub = (thickness_mm / 1000.0) / 0.3
    dt_bot = dt / (1.0 + r.mean_h_conv_bottom_w_per_m2k * r_sub)
    for _ in range(4):
        h_bot = pcb_natural_convection_h(
            dt_bot, 0.001, "horizontal_down", ambient_temp_c=25, half_short_side_m=0.002
        )
        dt_bot = dt / (1.0 + h_bot * r_sub)
    h_top = pcb_natural_convection_h(
        dt, 0.001, "horizontal_up", ambient_temp_c=25, half_short_side_m=0.002
    )
    h = 0.5 * (h_top + h_bot)
    assert r.edge_heat_w == pytest.approx(np.sum(h * dt * edge) * thickness_mm / 1000, rel=1e-5)


# ===========================================================================
# Source: test_auto_thermal_priors_and_buck_sources.py
# ===========================================================================


def _add_comp(
    board: BoardGeometry,
    ref: str,
    value: str,
    contacts: list[tuple[str, str, float, float]],
    *,
    footprint: str = "",
) -> None:
    board.components.append(
        Component(
            ref,
            ref,
            "TopLayer",
            contacts[0][2],
            contacts[0][3],
            value=value,
            footprint_name=footprint,
            pin_functions={str(i): fn for i, (fn, _, _, _) in enumerate(contacts, 1)},
        )
    )
    for i, (_, net, x, y) in enumerate(contacts, 1):
        board.pads.append(Pad(ref, str(i), net, "TopLayer", x, y, 0.8, 0.8))


def test_tier_hierarchy_and_auto_enabled_unconfirmed_heat_sources(demo_board) -> None:
    """Zero-manual-input thermal catalog auto-enables unconfirmed priors with tier separation."""
    # 1. Built-in demo preserves exact 4 mA teaching point (13.2 mW + 7 mW), unconfirmed
    demo_cat = ts.thermal_catalog(demo_board)
    demo_sources = {s["refdes"]: s for s in _enabled_sources(demo_cat, None)}
    assert set(demo_sources) == {"U1", "LDO1"}
    assert abs(demo_sources["U1"]["dissipation_w"] - 0.0132) < 1e-6
    assert abs(demo_sources["LDO1"]["dissipation_w"] - 0.0070) < 1e-6
    assert all(s["power_confirmed"] is False for s in demo_sources.values())

    # 2. Non-demo multi-rail MCU + LDO + pass-through MOSFET/shunt/inductor
    mcu_board = BoardGeometry(
        "mcu_board",
        stackup=[StackupLayer("TopLayer", 1, "copper", 35e-6)],
        polygons=[CopperPolygon("GND", "TopLayer", ((0, 0), (30, 0), (30, 20), (0, 20)))],
    )
    _add_comp(
        mcu_board,
        "U1",
        "STM32G431CBT6",
        [
            ("VDD", "3V3", 10.0, 10.0),
            ("VDDA", "3V3A", 11.0, 10.0),
            ("VBAT", "VBAT", 12.0, 10.0),
            ("VSS", "GND", 10.0, 12.0),
        ],
        footprint="LQFP-48_L7.0-W7.0",
    )
    _add_comp(
        mcu_board,
        "U2",
        "AMS1117-3.3",
        [("VIN", "+5V", 4.0, 10.0), ("VOUT", "3V3", 5.0, 10.0), ("GND", "GND", 4.0, 12.0)],
        footprint="SOT-223",
    )
    _add_comp(
        mcu_board,
        "Q1",
        "AO3400A",
        [("D", "+24V", 20.0, 10.0), ("S", "PHASE_U", 21.0, 10.0), ("G", "DRV_U", 20.0, 12.0)],
        footprint="SOT-23",
    )
    _add_comp(
        mcu_board,
        "R1",
        "5mR",
        [("1", "PHASE_U", 24.0, 10.0), ("2", "GND", 25.0, 10.0)],
        footprint="R1206",
    )
    cat_mcu = ts.thermal_catalog(mcu_board)
    rows_mcu = {r["ref"]: r for r in cat_mcu["components"]}
    assert rows_mcu["U1"]["auto_enable_heat"] is True
    assert rows_mcu["U1"]["power_confirmed"] is False
    assert 0.05 <= rows_mcu["U1"]["estimated_dissipation_w"] <= 0.20
    # Upstream LDO gets self-loss from downstream load draw
    assert rows_mcu["U2"]["auto_enable_heat"] is True
    assert rows_mcu["U2"]["estimated_dissipation_w"] > 0.02
    # Pass-through MOSFET and shunt remain unestimated & disabled when load current is unknown
    assert rows_mcu["Q1"]["estimated_dissipation_w"] is None
    assert rows_mcu["Q1"]["auto_enable_heat"] is False
    assert rows_mcu["R1"]["estimated_dissipation_w"] is None
    assert rows_mcu["R1"]["auto_enable_heat"] is False

    # 3. High-power Application SoC (RK3588, FCBGA-1088) must sit far above STM32F103
    soc_board = replace(
        mcu_board,
        components=[
            Component(
                "U100",
                "U100",
                "TopLayer",
                15.0,
                10.0,
                value="RK3588",
                footprint_name="FCBGA-1088_L23.0-W23.0",
                pin_functions={"1": "VDD_CPU_BIG0_S0", "2": "VDD_GPU_S0", "3": "VSS"},
            )
        ],
        pads=[
            Pad("U100", "1", "VDD_CPU_BIG0_S0", "TopLayer", 14.0, 10.0, 0.4, 0.4),
            Pad("U100", "2", "VDD_GPU_S0", "TopLayer", 15.0, 10.0, 0.4, 0.4),
            Pad("U100", "3", "GND", "TopLayer", 16.0, 10.0, 0.4, 0.4),
        ],
    )
    cat_soc = ts.thermal_catalog(soc_board)
    soc_row = cat_soc["components"][0]
    assert soc_row["family"] == "FCBGA-1088"
    assert soc_row["auto_enable_heat"] is True
    assert soc_row["power_confirmed"] is False
    assert soc_row["estimated_dissipation_w"] >= 3.0
    assert soc_row["estimated_dissipation_w"] > 15.0 * rows_mcu["U1"]["estimated_dissipation_w"]


def test_buck_u_prefixed_inductor_and_kelvin_sense_exclusion() -> None:
    """2-terminal U*/PL* inductors beat PMIC remote VOUT/FB sense pins as rail sources."""
    two_pins = (PinRecord("U8", "1", net="SW"), PinRecord("U8", "2", net="VDD_CPU_BIG0_S0"))
    eight_pins = tuple(PinRecord("U8", str(i), net=f"N{i}") for i in range(8))
    assert _role("U8", two_pins, "IND-SMD") == "inductor_bead"
    assert _role("U8", two_pins, "240nH") == "inductor_bead"
    assert _role("U8", eight_pins, "IND-SMD") != "inductor_bead"
    assert _role("U8", two_pins, "SN74LVC1G08NH") != "inductor_bead"

    assert supply_voltage_prior("VDD_CPU_BIG0_S0") == 0.85
    assert supply_voltage_prior("VDD2_DDR_S3") == 1.1
    assert supply_voltage_prior("VDD_CPU_CLK") is None

    board = BoardGeometry("buck_sense")
    _add_comp(board, "J1", "USB_IN", [("VBUS", "5V", 1.0, 5.0), ("GND", "GND", 1.0, 7.0)])
    _add_comp(
        board,
        "U7",
        "RK860-2",
        [
            ("VIN", "5V", 5.0, 5.0),
            ("SW", "SW_CPU", 6.0, 5.0),
            ("VOUT", "VDD_CPU_BIG0_S0", 6.0, 6.0),
            ("GND", "GND", 5.0, 7.0),
        ],
    )
    _add_comp(
        board,
        "U8",
        "240nH",
        [("1", "SW_CPU", 9.0, 5.0), ("2", "VDD_CPU_BIG0_S0", 11.0, 5.0)],
        footprint="IND_SMD",
    )
    _add_comp(
        board,
        "U139",
        "RK3588",
        [("VDD_CPU", "VDD_CPU_BIG0_S0", 18.0, 5.0), ("VSS", "GND", 18.0, 7.0)],
        footprint="FCBGA-1088",
    )

    intent = draft_power_intent_from_board(board)
    rail = intent.get_rail("VDD_CPU_BIG0_S0")
    assert rail is not None
    assert rail.source_refs == ["U8"]
    assert rail.load_refs == ["U139"]
    assert rail.nominal_voltage_v == 0.85
    assert rail.voltage_inferred is True


def test_coupled_scope_contract_and_same_rail_decap_return_anchoring(demo_board) -> None:
    """Coupled rail solve reports copper_joule_only and anchors ungrounded FETs."""
    board = BoardGeometry(
        "half_bridge_pgnd",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", 35e-6),
            StackupLayer("Core", 2, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 3, "copper", 35e-6),
        ],
        polygons=[
            CopperPolygon("DCBUS", "TopLayer", ((0, 0), (25, 0), (25, 6), (0, 6))),
            CopperPolygon("PGND", "BottomLayer", ((0, 0), (25, 0), (25, 10), (0, 10))),
            CopperPolygon("GND", "TopLayer", ((0, 11), (5, 11), (5, 13), (0, 13))),
        ],
        vias=[
            Via("PGND", 3.0, 8.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("PGND", 21.0, 8.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        ],
    )
    # High-side MOSFETs Q1 (input switch) and Q5 (phase high-side) have no ground pins
    _add_comp(board, "Q1", "NMOS", [("S", "VIN", 1.0, 3.0), ("D", "DCBUS", 3.0, 3.0)])
    _add_comp(board, "Q5", "NMOS", [("D", "DCBUS", 21.0, 3.0), ("S", "SW_U", 23.0, 3.0)])
    # Input & bus decoupling capacitors bridge DCBUS <-> PGND near Q1 and Q5
    _add_comp(board, "C1", "10uF", [("1", "DCBUS", 3.0, 5.0), ("2", "PGND", 3.0, 8.0)])
    _add_comp(board, "C2", "10uF", [("1", "DCBUS", 21.0, 5.0), ("2", "PGND", 21.0, 8.0)])

    bundle = run_board_analysis(
        board,
        net="DCBUS",
        current_a=4.0,
        source_refs=["Q1"],
        sink_refs=["Q5"],
        coupled=True,
        include_loop_gnd=True,
        skip_return_path=True,
        dx_mm=0.5,
    )
    assert bundle.loop_ir_result is not None
    assert bundle.loop_ir_result.gnd_net == "PGND"
    assert bundle.loop_ir_result.gnd_result.effective_resistance_ohm < 0.02

    compact = bundle_to_compact_dict(bundle)
    et = compact["electro_thermal"]
    assert et["thermal_scope"] == "copper_joule_only"
    assert et["converged"] is True
    assert bundle.precheck["is_copper_stress"] is False

    demo_path = demo_board_path()
    from eprjphys.orchestration.intent_io import load_or_draft_intent

    demo_intent, _ = load_or_draft_intent(
        demo_board,
        board_path=demo_path,
        intent_path=demo_path.with_name("power-intent.yaml"),
    )
    demo_bundle = run_board_analysis(
        demo_board,
        intent=demo_intent,
        net="3V3",
        coupled=True,
        skip_return_path=True,
        device_powers_w={"U1": 0.1},
    )
    demo_et = bundle_to_compact_dict(demo_bundle)["electro_thermal"]
    assert demo_et["thermal_scope"] == "board_with_devices"
    assert demo_bundle.precheck["is_copper_stress"] is True


def test_schur_roi_covers_subgrid_narrow_neck() -> None:
    """Coarse 0.5 mm solve + 0.1 mm Schur ROI matches full 0.1 mm within 2% on a 0.2 mm neck."""
    copper = [box(0, 0, 14, 6), box(14, 3.1, 16, 3.3), box(16, 0, 30, 6)]
    board = BoardGeometry(
        "neck",
        polygons=[CopperPolygon("N", "T", tuple(p.exterior.coords)) for p in copper],
        stackup=[StackupLayer("T", 1, "copper", 35e-6)],
    )
    srcs = [TerminalSpec("P", "T", box(0, 0, 0.5, 6), voltage_v=1.0)]
    snks = [TerminalSpec("Q", "T", box(29.5, 0, 30, 6), current_a=1.0)]
    ref = solve_dc_ir_from_board(
        board, "N", srcs, snks, dx_mm=0.1, dy_mm=0.1, grid_origin_mm=(0, 0)
    )
    schur = solve_dc_ir_from_board(
        board,
        "N",
        srcs,
        snks,
        dx_mm=0.5,
        dy_mm=0.5,
        grid_origin_mm=(0, 0),
        refine_hotspots=True,
        roi_dx_mm=0.1,
        roi_bc_mode="schur",
    )
    rel_err = abs(schur.max_ir_drop_v / ref.max_ir_drop_v - 1.0)
    assert rel_err < 0.02
    assert schur.balance.passed
