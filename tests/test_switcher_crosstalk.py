from pathlib import Path

import numpy as np
import pytest

from eprjphys.pipeline import load_board_cached
from eprjphys.solvers.peec_25d import cross_section, mutual_h, rectangular_self_h
from eprjphys.solvers.switcher_noise import Switcher, solve_crosstalk, spectrum


def test_parallel_strip_and_microstrip():
    a = np.zeros(3)
    b = np.array([0.01, 0, 0])
    shift = np.array([0, 0.001, 0])
    exact = 2e-7 * (0.01 * np.arcsinh(10) - np.hypot(0.01, 0.001) + 0.001)
    assert mutual_h(a, b, a + shift, b + shift) == pytest.approx(exact, rel=1e-10)
    assert rectangular_self_h(0.01, 0.001, 35e-6) == pytest.approx(7e-9, rel=0.02)
    assert cross_section(0.2, 0.1, 4)["z0_ohm"] == pytest.approx(51.0, rel=0.02)


def test_recovery_and_interleaving():
    _, v, hot, coil, info = spectrum(Switcher("SW", phases=3, qrr_nc=4, dead_ns=100), 20)
    assert info["fall_damping"] > info["hard_damping"]
    assert info["recovery_peak_a"] == 2
    for wave in (v, hot, coil):
        assert np.all(wave[np.arange(1, 21) % 3 != 0] == 0)


def test_receiver_reciprocity():
    b = load_board_cached(Path("src/eprjphys/demo/eprjphys_demo.epro2"))
    data = solve_crosstalk(b, {"harmonics": 20, "receivers": {"USB_DP": {"family": "open_drain"}}})
    victims = data["sources"][0]["victims"]
    assert victims
    for v in victims:
        for state in ("high", "low"):
            for bw in ("full", "scope"):
                wave = v[state][bw]
                assert sum(wave["segment_mv"]) == pytest.approx(wave["peak_mv"], abs=1e-9)


def test_directed_hot_loop_and_ground_voltage():
    from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment

    board = BoardGeometry("loop", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    for y, net in enumerate(["VIN", "GND", "SW", "RESET"]):
        board.traces.append(TraceSegment(net, "Top", (0, y), (5, y), 0.4))
        for ref, x in [("C", 0), ("U", 5)]:
            board.pads.append(Pad(ref, str(y), net, "Top", x, y, 0.4, 0.4))
    source = {
        "net": "SW",
        "hot_loops": [dict(net="VIN", start="C", end="U"), dict(net="GND", start="U", end="C")],
    }
    data = solve_crosstalk(
        board, dict(switchers=[source], victims=["RESET"], harmonics=8, dx_mm=0.25)
    )
    row = data["sources"][0]
    assert row["source"]["loop_ohm"] > 0
    assert row["source"]["loop_nh"] > 0
    assert np.isfinite(row["field"]["h_a_m"]).all()
    assert np.isfinite(row["victims"][0]["high"]["scope"]["peak_mv"])


def test_rectangular_mutual_against_parallel_filament_quadrature():
    from eprjphys.solvers.peec_25d import parallel_mutual_h, rectangular_mutual_h

    left = (0.01, 0.001, 35e-6)
    right = (0.008, 0.0006, 18e-6)
    offset = 0.0003
    horizontal = 0.0015
    vertical = 0.0004
    roots, weights = np.polynomial.legendre.leggauss(10)
    u, v, w, t = np.ix_(roots, roots, roots, roots)
    distance = np.hypot(
        horizontal + (v * right[1] - u * left[1]) / 2, vertical + (t * right[2] - w * left[2]) / 2
    )
    exact = parallel_mutual_h(left[0], distance, right[0], offset)
    for _ in range(4):
        exact = exact @ (weights / 2)
    actual = rectangular_mutual_h(*left, *right, offset, horizontal, vertical)
    assert actual == pytest.approx(exact, rel=1e-5, abs=1e-16)
    assert rectangular_mutual_h(*right, *left, -offset, horizontal, vertical) == pytest.approx(
        actual, rel=1e-6, abs=1e-16
    )
    assert rectangular_mutual_h(*left, *left, 0, 0, 0) == pytest.approx(
        rectangular_self_h(*left), rel=1e-6, abs=1e-16
    )


def test_same_xy_requires_a_receiver_via():
    from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment, Via

    board = BoardGeometry(
        "crossover",
        stackup=[
            StackupLayer("T", 0, "copper", 35e-6),
            StackupLayer("FR", 1, "dielectric", 0.2e-3),
            StackupLayer("B", 2, "copper", 35e-6),
        ],
    )
    board.traces = [
        TraceSegment("SW", "T", (0, 0), (4, 0), 0.3),
        TraceSegment("CLK", "T", (0, 1), (2, 1), 0.2),
        TraceSegment("CLK", "B", (2, 1), (4, 1), 0.2),
    ]
    options = dict(switchers=[dict(net="SW")], victims=["CLK"], harmonics=5)
    assert not solve_crosstalk(board, options)["sources"][0]["victims"][0]["connected"]
    board.vias.append(Via("CLK", 2, 1, 0.2, 0.4, "T", "B"))
    assert solve_crosstalk(board, options)["sources"][0]["victims"][0]["connected"]
