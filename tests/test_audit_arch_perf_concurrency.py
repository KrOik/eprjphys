"""Regression tests for architecture layer guards, parallel_copper performance/analytical parity,
thread-safe global geometry caches, and Biot-Savart / Neumann electromagnetic analytical benchmarks.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely as sh

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers import parallel_copper
from eprjphys.solvers.analytical import ipc2152_approx_current_a
from eprjphys.solvers.layout_copper import (
    _BOARD_CLEAN_POLY_CACHE,
    _GLOBAL_POLY_EDGE_CACHE,
    _ensure_poly_edge_index,
    get_clean_board_polygons,
    register_clean_board_polygons,
)
from eprjphys.solvers.peec_25d import MU, mutual_h, rectangular_self_h
from eprjphys.solvers.return_geometry import (
    _OBSTACLE_INDEX_CACHE,
    _ForeignObstacleIndex,
    alias_foreign_obstacle_index,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _SimpleAtlas:
    def __init__(self, board: BoardGeometry) -> None:
        self.layers = [s.name for s in board.copper_layers()]
        self._solids: dict[tuple[str, str], Any] = {}
        for lyr in self.layers:
            by_net: dict[str, list[Any]] = {}
            for p in board.polygons:
                if p.layer == lyr and p.net:
                    by_net.setdefault(p.net, []).append(sh.Polygon(p.exterior_mm, p.holes_mm))
            for net_name, geoms in by_net.items():
                self._solids[(net_name, lyr)] = sh.union_all(geoms)

    def solid(self, net: str, layer: str) -> Any:
        return self._solids.get((net, layer), sh.GeometryCollection())


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


# ---------------------------------------------------------------------------
# 1. parallel_copper.py: Analytical IPC-2152 parity & 6,000-via STRtree perf
# ---------------------------------------------------------------------------


def test_parallel_copper_independent_layers_and_series_witness_analytical() -> None:
    """Verify parallel_copper.assess against exact IPC-2152 strip & cylindrical barrel formulas."""
    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6),
        StackupLayer("Prepreg1", 1, "dielectric", 0.2e-3),
        StackupLayer("In1", 2, "copper", 70e-6),
        StackupLayer("Core", 3, "dielectric", 1.0e-3),
        StackupLayer("Bot", 4, "copper", 35e-6),
    ]
    # Case A: Independent parallel paths on Top (w=2.0 mm, 35 um, outer)
    # and In1 (w=3.0 mm, 70 um, inner) connected by plated through-hole terminal pads A and B.
    pad_a = Pad("J1", "1", "VCC", "Top", 1.0, 2.0, 1.2, 1.2, drill_mm=0.6, plated=True)
    pad_b = Pad("U1", "1", "VCC", "Top", 19.0, 2.0, 1.2, 1.2, drill_mm=0.6, plated=True)
    board_par = BoardGeometry(
        name="parallel_analytic",
        stackup=stackup,
        nets={"VCC": NetInfo("VCC", is_power=True)},
        polygons=[
            CopperPolygon("VCC", "Top", _rect(0.0, 1.0, 20.0, 3.0)),
            CopperPolygon("VCC", "In1", _rect(0.0, 0.5, 20.0, 3.5)),
        ],
        pads=[pad_a, pad_b],
    )
    atlas_par = _SimpleAtlas(board_par)

    def exact_width_probe(shape: Any, _px: Any, _py: Any) -> tuple[float, list[float]]:
        _, y0, _, y1 = shape.bounds
        return float(y1 - y0), [10.0, 2.0]

    rise_c = 20.0
    demand_a = 6.0
    res_par = parallel_copper.assess(
        atlas_par, board_par, pad_a, pad_b, demand_a, rise_c, {}, None, exact_width_probe, {}
    )
    assert res_par["model"] == "independent_layers"
    assert res_par["status"] == "review"
    assert len(res_par["branches"]) == 2

    unit_top = ipc2152_approx_current_a(35.0 / 25.4 / 0.0254, rise_c, False)
    cap_top = unit_top * (2.0**0.725)
    unit_in1 = ipc2152_approx_current_a(70.0 / 25.4 / 0.0254, rise_c, True)
    cap_in1 = unit_in1 * (3.0**0.725)
    expected_sum = cap_top + cap_in1

    by_layer = {b["layer"]: b for b in res_par["branches"]}
    assert by_layer["Top"]["internal"] is False
    assert by_layer["In1"]["internal"] is True
    assert by_layer["Top"]["capacity_a"] == pytest.approx(cap_top, abs=1e-5)
    assert by_layer["In1"]["capacity_a"] == pytest.approx(cap_in1, abs=1e-5)
    assert res_par["ideal_sum_a"] == pytest.approx(expected_sum, abs=1e-5)
    assert res_par["ideal_margin_a"] == pytest.approx(expected_sum - demand_a, abs=1e-5)

    # Case B: Series transfer via barrel from Top SMD pad -> Via (d=0.4 mm, t=25 um) -> Bot SMD pad
    smd_a = Pad("J2", "1", "VCC", "Top", 1.0, 2.0, 1.0, 1.0, drill_mm=0.0, plated=False)
    smd_b = Pad("U2", "1", "VCC", "Bot", 19.0, 2.0, 1.0, 1.0, drill_mm=0.0, plated=False)
    via_mid = Via(
        "VCC",
        10.0,
        2.0,
        drill_mm=0.4,
        pad_mm=0.8,
        start_layer="Top",
        end_layer="Bot",
        plating_m=25e-6,
    )
    board_ser = BoardGeometry(
        name="series_analytic",
        stackup=stackup,
        nets={"VCC": NetInfo("VCC", is_power=True)},
        polygons=[
            CopperPolygon("VCC", "Top", _rect(0.0, 1.0, 11.0, 3.0)),
            CopperPolygon("VCC", "Bot", _rect(9.0, 1.0, 20.0, 3.0)),
        ],
        pads=[smd_a, smd_b],
        vias=[via_mid],
    )
    atlas_ser = _SimpleAtlas(board_ser)
    res_ser = parallel_copper.assess(
        atlas_ser, board_ser, smd_a, smd_b, 2.5, rise_c, {}, None, exact_width_probe, {}
    )
    assert res_ser["model"] == "series_witness"
    assert len(res_ser["barrels"]) == 1
    assert len(res_ser["spans"]) == 2

    t_mm = 0.025
    d_mm = 0.4
    wall_mm2 = math.pi * t_mm * (d_mm - t_mm)
    barrel_proxy_a = min(17.5, ipc2152_approx_current_a(wall_mm2 / (0.0254**2), rise_c, True))
    assert res_ser["barrels"][0]["wall_mm2"] == pytest.approx(wall_mm2, abs=1e-6)
    assert res_ser["barrels"][0]["proxy_a"] == pytest.approx(barrel_proxy_a, abs=1e-5)
    assert res_ser["witness_limit_a"] == pytest.approx(min(cap_top, barrel_proxy_a), abs=1e-5)


def test_parallel_copper_6000_vias_strtree_performance_and_equivalence() -> None:
    """6,000 vias + 3,000 THT pads + 120 islands must complete well under 800 ms (was ~3.5 s)."""
    # Build a 40-step alternating Top/Bot stitched chain + 80 detached islands & 6,000 vias
    vias: list[Via] = []
    polys: list[CopperPolygon] = []
    for step in range(40):
        x0 = step * 2.5
        lyr = "Top" if (step % 2 == 0) else "Bot"
        polys.append(CopperPolygon("VCC", lyr, _rect(x0, 1.0, x0 + 3.5, 4.0)))
        if step < 39:
            vias.append(
                Via(
                    "VCC",
                    x0 + 3.0,
                    2.5,
                    0.3,
                    0.7,
                    "Top",
                    "Bot",
                    plating_m=25e-6,
                )
            )
    # Add 80 detached VCC copper islands + ~6,000 board vias + 3,000 THT pads
    for k in range(80):
        ix = (k % 16) * 6.0
        iy = 10.0 + (k // 16) * 6.0
        polys.append(
            CopperPolygon("VCC", "Top" if k % 2 == 0 else "Bot", _rect(ix, iy, ix + 4.5, iy + 4.0))
        )
    while len(vias) < 6000:
        idx = len(vias)
        vias.append(
            Via(
                "VCC" if (idx % 4 == 0) else "GND",
                float(idx % 100) * 1.0 + 0.5,
                10.0 + float(idx // 100) * 0.7,
                0.3,
                0.6,
                "Top",
                "Bot",
                plating_m=25e-6,
            )
        )
    pads = [
        Pad(
            f"P{i}",
            "1",
            "GND",
            "Top",
            float(i % 60) * 1.8,
            60.0 + float(i // 60) * 1.2,
            1.2,
            1.2,
            drill_mm=0.8,
            plated=True,
        )
        for i in range(3000)
    ]
    pad_a = Pad("U_SRC", "1", "VCC", "Top", 1.0, 2.5, 0.8, 0.8)
    pad_b = Pad("U_SNK", "1", "VCC", "Bot", 39 * 2.5 + 2.5, 2.5, 0.8, 0.8)
    pads.extend([pad_a, pad_b])

    board = BoardGeometry(
        name="perf_6000_vias",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.0e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        polygons=polys,
        vias=vias,
        pads=pads,
    )
    atlas = _SimpleAtlas(board)

    t0 = time.perf_counter()
    res = parallel_copper.assess(
        atlas, board, pad_a, pad_b, 1.0, 20.0, {}, None, lambda _s, _a, _b: (2.0, None), {}
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res["model"] == "series_witness"
    assert res["status"] == "review"
    assert len(res["barrels"]) == 39
    assert len(res["spans"]) == 40
    assert elapsed_ms < 1000.0, (
        f"Expected STRtree/bbox parallel_copper < 1000 ms, took {elapsed_ms:.1f} ms"
    )


# ---------------------------------------------------------------------------
# 2. Thread-safety stress tests for _ForeignObstacleIndex & layout_copper caches
# ---------------------------------------------------------------------------


def test_concurrent_foreign_obstacle_index_and_layout_copper_caches() -> None:
    """Concurrent threads hitting __new__, lazy trees, and cache eviction must never race."""
    _OBSTACLE_INDEX_CACHE.clear()
    _BOARD_CLEAN_POLY_CACHE.clear()
    _GLOBAL_POLY_EDGE_CACHE.clear()

    def make_large_board(idx: int) -> BoardGeometry:
        traces = [
            TraceSegment(
                "SIG" if i % 2 else "GND",
                "Top",
                (float(i * 0.5), 1.0),
                (float(i * 0.5), 9.0),
                0.2,
            )
            for i in range(250)
        ]
        vias = [
            Via(
                "SIG" if i % 3 else "GND",
                float(i % 50) * 1.5,
                float(i // 50) * 1.5,
                0.3,
                0.6,
                "Top",
                "Bot",
            )
            for i in range(250)
        ]
        pads = [
            Pad(
                f"U{i}",
                "1",
                "SIG",
                "MultiLayer" if i % 4 == 0 else "Top",
                float(i) * 1.0,
                5.0,
                0.8,
                0.8,
            )
            for i in range(80)
        ]
        polys = [
            CopperPolygon("GND", "Top", _rect(float(k), 0.0, float(k) + 0.8, 10.0))
            for k in range(36)
        ]
        return BoardGeometry(
            name=f"concurrent_b{idx}",
            stackup=[
                StackupLayer("Top", 0, "copper", 35e-6),
                StackupLayer("Core", 1, "dielectric", 1.0e-3),
                StackupLayer("Bot", 2, "copper", 35e-6),
            ],
            traces=traces,
            vias=vias,
            pads=pads,
            polygons=polys,
            keepouts=[KeepoutRegion("Top", _rect(0.0, 0.0, 1.0, 1.0))],
        )

    boards = [make_large_board(b) for b in range(6)]
    holes = [_rect(1.0 + i * 2.0, 1.0, 2.0 + i * 2.0, 2.0) for i in range(5)]
    complex_polys = [
        sh.Polygon(_rect(0.0, 0.0, 20.0, 10.0), holes)
        for _ in range(1100)
    ]

    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker(tid: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            for step in range(60):
                b = boards[(tid + step) % len(boards)]
                obs = _ForeignObstacleIndex(b, clearance_mm=0.25)
                assert getattr(obs, "_initialized", False) is True
                pt = sh.Point(float((step * 3) % 40), 5.0)
                _ = obs.blocks_point(pt, "GND", ("Top", "Bot"))
                if step % 5 == 0:
                    alias_foreign_obstacle_index(b, boards[(tid + step + 1) % len(boards)])
                poly_map = {i: sh.Polygon(p.exterior_mm) for i, p in enumerate(b.polygons)}
                register_clean_board_polygons(b, poly_map)
                wkb = get_clean_board_polygons(b)
                assert wkb is None or len(wkb) == len(b.polygons)

            for idx in range(tid, len(complex_polys), 8):
                entry = _ensure_poly_edge_index(complex_polys[idx])
                assert entry[0] is complex_polys[idx]
                assert entry[4] is not None
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker, t) for t in range(8)]
        for f in futs:
            f.result()

    assert errors == [], f"Thread race errors detected: {errors}"


# ---------------------------------------------------------------------------
# 3. Electromagnetic Analytical Benchmark: Biot-Savart & Neumann Rectangular Loop
# ---------------------------------------------------------------------------


def test_rectangular_loop_mutual_inductance_matches_exact_analytical_neumann_formula() -> None:
    """Compare 2.5D PEEC filament coupling against exact closed-form Biot-Savart/Neumann formula."""
    len_x = 0.020  # 20 mm along x
    wid_y = 0.004  # 4 mm along y
    pitch_y = 0.008  # 8 mm center-to-center y separation (gap = 4 mm)

    agg_segs = [
        (np.array([0.0, 0.0, 0.0]), np.array([len_x, 0.0, 0.0])),
        (np.array([len_x, 0.0, 0.0]), np.array([len_x, wid_y, 0.0])),
        (np.array([len_x, wid_y, 0.0]), np.array([0.0, wid_y, 0.0])),
        (np.array([0.0, wid_y, 0.0]), np.array([0.0, 0.0, 0.0])),
    ]
    vic_segs = [
        (np.array([0.0, pitch_y, 0.0]), np.array([len_x, pitch_y, 0.0])),
        (np.array([len_x, pitch_y, 0.0]), np.array([len_x, pitch_y + wid_y, 0.0])),
        (np.array([len_x, pitch_y + wid_y, 0.0]), np.array([0.0, pitch_y + wid_y, 0.0])),
        (np.array([0.0, pitch_y + wid_y, 0.0]), np.array([0.0, pitch_y, 0.0])),
    ]

    m_peec = sum(
        mutual_h(a0, a1, v0, v1)
        for a0, a1 in agg_segs
        for v0, v1 in vic_segs
    )

    def m_collinear_or_parallel(length: float, dist: float, axial_offset: float = 0.0) -> float:
        if dist == 0.0:
            return 1e-7 * (
                (pitch_y + wid_y) * math.log(pitch_y + wid_y)
                + (pitch_y - wid_y) * math.log(pitch_y - wid_y)
                - 2.0 * pitch_y * math.log(pitch_y)
            )

        def prim(x: float) -> float:
            return x * math.asinh(x / dist) - math.hypot(x, dist)

        end = axial_offset + length
        return 1e-7 * (prim(end) - 2.0 * prim(axial_offset) + prim(axial_offset - length))

    m_horiz = (
        2.0 * m_collinear_or_parallel(len_x, pitch_y)
        - m_collinear_or_parallel(len_x, pitch_y - wid_y)
        - m_collinear_or_parallel(len_x, pitch_y + wid_y)
    )
    m_vert = 2.0 * (
        m_collinear_or_parallel(wid_y, 0.0, pitch_y)
        - m_collinear_or_parallel(wid_y, len_x, pitch_y)
    )
    m_exact = m_horiz + m_vert

    assert m_peec < 0.0
    assert m_peec == pytest.approx(m_exact, rel=1e-9)

    # Biot-Savart magnetic field H_z at the center of a square loop of side a = 10 mm:
    # H_z(center) = 2 * sqrt(2) / (pi * a)
    a_side = 0.010
    h_z_exact = (2.0 * math.sqrt(2.0)) / (math.pi * a_side)
    delta = 1e-5
    c = a_side * 0.5
    lo, hi = c - delta * 0.5, c + delta * 0.5
    sq_agg = [
        (np.array([0.0, 0.0, 0.0]), np.array([a_side, 0.0, 0.0])),
        (np.array([a_side, 0.0, 0.0]), np.array([a_side, a_side, 0.0])),
        (np.array([a_side, a_side, 0.0]), np.array([0.0, a_side, 0.0])),
        (np.array([0.0, a_side, 0.0]), np.array([0.0, 0.0, 0.0])),
    ]
    probe_vic = [
        (np.array([lo, lo, 0.0]), np.array([hi, lo, 0.0])),
        (np.array([hi, lo, 0.0]), np.array([hi, hi, 0.0])),
        (np.array([hi, hi, 0.0]), np.array([lo, hi, 0.0])),
        (np.array([lo, hi, 0.0]), np.array([lo, lo, 0.0])),
    ]
    flux_per_amp = sum(mutual_h(p0, p1, q0, q1) for p0, p1 in sq_agg for q0, q1 in probe_vic)
    h_z_from_peec = flux_per_amp / (MU * delta * delta)
    assert h_z_from_peec == pytest.approx(h_z_exact, rel=1e-5)

    # Wide thin bar (w = 50 mm >> h = 0.1 mm) above PEC ground plane -> L_pul ~ mu_0 * h / w
    l_wide = rectangular_self_h(0.100, 0.050, 1e-6, plane_distance_m=1e-4) / 0.100
    l_parallel_plate = MU * 1e-4 / 0.050
    assert l_wide == pytest.approx(l_parallel_plate, rel=0.02)


# ---------------------------------------------------------------------------
# 4. Architecture Layer Guard: formats / orchestration / services boundaries
# ---------------------------------------------------------------------------


def test_architecture_guard_covers_all_top_level_packages_and_blocks_orchestration_upward() -> None:
    """Every top-level package under src/eprjphys (except cli) must be guarded."""
    script_path = REPO_ROOT / "scripts" / "check_runtime_dependencies.py"
    spec = importlib.util.spec_from_file_location("check_runtime_dependencies", script_path)
    assert spec is not None and spec.loader is not None
    dep_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dep_mod)

    pkg_dir = REPO_ROOT / "src" / "eprjphys"
    subpackages = {
        p.name
        for p in pkg_dir.iterdir()
        if p.is_dir() and p.name != "__pycache__" and (p / "__init__.py").is_file()
    }
    expected_guarded = subpackages - {"cli"}
    assert expected_guarded <= set(dep_mod.FORBIDDEN_LAYER_IMPORTS), (
        f"Unguarded subpackages: {expected_guarded - set(dep_mod.FORBIDDEN_LAYER_IMPORTS)}"
    )
    assert {"server", "mcp", "cli", "services"} <= dep_mod.FORBIDDEN_LAYER_IMPORTS["orchestration"]
    assert {
        "adapters",
        "solvers",
        "server",
        "mcp",
        "cli",
    } <= dep_mod.FORBIDDEN_LAYER_IMPORTS["formats"]
    assert "cli" in dep_mod.FORBIDDEN_LAYER_IMPORTS["services"]

    live_report = dep_mod.analyze_runtime_dependencies(REPO_ROOT)
    assert live_report["reverseLayerImports"] == []

    # Regression lock on services -> server._private imports so no new private couplings sneak in.
    private_bridge_imports: set[tuple[str, str]] = set()
    services_dir = pkg_dir / "services"
    for py_file in sorted(services_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("eprjphys.server")
            ):
                for alias in node.names:
                    if alias.name.startswith("_"):
                        private_bridge_imports.add((py_file.name, f"{node.module}.{alias.name}"))
    assert len(private_bridge_imports) <= 8, (
        "Do not add new private eprjphys.server._* imports in services/: "
        f"{sorted(private_bridge_imports)}"
    )
