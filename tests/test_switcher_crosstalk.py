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


def test_pec_images_orientation_reciprocity_and_distance():
    from eprjphys.solvers.peec_25d import parallel_mutual_h, rectangular_mutual_h

    length, height, spacing = 0.01, 0.0002, 0.0007
    a = np.array([0, 0, height])
    b = a + [length, 0, 0]
    c, d = a + [0, spacing, 0], b + [0, spacing, 0]
    expected = parallel_mutual_h(length, spacing) - parallel_mutual_h(
        length, np.hypot(spacing, 2 * height)
    )
    for ends in [(a, b, c, d), (c, d, a, b), (d, c, b, a)]:
        assert mutual_h(*ends, plane_z_m=0) == pytest.approx(expected, rel=1e-10)
    b, d = a + [0, 0, height], c + [0, 0, height]
    assert mutual_h(a, b, c, d, plane_z_m=0) > mutual_h(a, b, c, d) > 0
    with pytest.raises(ValueError, match="half-spaces"):
        mutual_h(a, b, c, d, plane_z_m=1.5 * height)

    bar = (length, 0.0005, 35e-6)
    near = rectangular_self_h(*bar, plane_distance_m=height)
    far = rectangular_self_h(*bar, plane_distance_m=10 * height)
    assert 0 < near < far < rectangular_self_h(*bar)
    assert rectangular_mutual_h(*bar, *bar, 0, 0, 0, image_depth_m=2 * height) == pytest.approx(
        near, rel=1e-6
    )


def test_plane_requires_coverage_and_honours_termination_aliases():
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer, TraceSegment

    board = BoardGeometry(
        "parallel",
        stackup=[
            StackupLayer("S", 0, "copper", 35e-6),
            StackupLayer("D", 1, "dielectric", 0.20e-3, permittivity=4.2),
            StackupLayer("G", 2, "copper", 35e-6),
        ],
    )
    outline = ((0, 0), (20, 0), (20, 16), (0, 16))
    board.polygons = [CopperPolygon("GND", "G", outline)]
    for y, net in [(10, "VIN"), (11.5, "GND"), (8.5, "SW"), (7, "CLK")]:
        width = 0.25 if net == "CLK" else 0.8
        board.traces.append(TraceSegment(net, "S", (5, y), (15, y), width))
        for ref, x in [("C", 5), ("U", 15)]:
            board.pads.append(Pad(ref, net, net, "S", x, y, 0.8, 0.8))
    source = dict(
        net="SW",
        hot_loops=[dict(net="VIN", start="C", end="U"), dict(net="GND", start="U", end="C")],
    )

    def solve(dx=0.25, images=True, **options):
        cfg = dict(
            switchers=[dict(source, plane_images=images)],
            victims=["CLK"],
            harmonics=8,
            dx_mm=dx,
            receivers={"CLK": options},
        )
        return solve_crosstalk(board, cfg)["sources"][0]

    result = solve(driver_ohm=50, receiver_ohm=50, receiver_pf=0)
    info = result["source"]
    assert info["loop_model"] == "rectangular_bars"
    assert info["loop_reference_layer"] == "G"
    assert info["loop_nh"] == pytest.approx(3.87, rel=0.01)
    assert info["loop_nh"] == pytest.approx(info["loop_free_space_nh"] + info["loop_image_nh"])
    assert solve(dx=0.5)["source"]["loop_nh"] == pytest.approx(info["loop_nh"])
    assert (
        result["victims"]
        == solve(high_ohm=50, low_ohm=50, termination_ohm=50, input_pf=0)["victims"]
    )
    assert solve(images=False)["source"]["loop_nh"] == pytest.approx(info["loop_free_space_nh"])
    # The slot lies away from every segment midpoint.
    hole = ((6, 8), (7, 8), (7, 13), (6, 13))
    board.polygons = [CopperPolygon("GND", "G", outline, (hole,))]
    split = solve()["source"]
    assert split["loop_reference_layer"] is None
    assert split["loop_nh"] == pytest.approx(info["loop_free_space_nh"])
    with pytest.raises(ValueError, match="positive"):
        solve(driver_ohm=0)


def test_switch_net_spanning_a_plane_uses_each_segments_own_side():
    from shapely.geometry import LineString

    from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
    from eprjphys.solvers.mesh_25d import _board_layer_z_positions_mm
    from eprjphys.solvers.switcher_noise import _ground_planes, _line_params

    layers = [
        StackupLayer("F", 0, "copper", 35e-6),
        StackupLayer("prepreg", 1, "dielectric", 0.2e-3),
        StackupLayer("G", 2, "copper", 35e-6),
        StackupLayer("core", 3, "dielectric", 0.2e-3),
        StackupLayer("B", 4, "copper", 35e-6),
    ]
    plane = CopperPolygon("GND", "G", ((-5, -5), (15, -5), (15, 5), (-5, 5)))
    victim = TraceSegment("DATA", "F", (0, 0), (10, 0), 0.2)
    front = TraceSegment("SW", "F", (0, 2), (10, 2), 0.4)
    back = TraceSegment("SW", "B", (0, 1), (10, 1), 0.4)

    def magnetic(*traces):
        board = BoardGeometry("mixed", stackup=layers, traces=[victim, *traces], polygons=[plane])
        z = _board_layer_z_positions_mm(board)
        lines = [(LineString([t.start_mm, t.end_mm]), z[t.layer], t.width_mm) for t in traces]
        s = 2j * np.pi * np.array([1e6, 1e9])
        planes = _ground_planes(board, z)
        return _line_params(
            board, victim, lines, z, Switcher("SW"), s, None, None, None, {}, planes
        )[3]

    np.testing.assert_allclose(magnetic(front, back), magnetic(front) + magnetic(back), atol=1e-19)
    assert abs(magnetic(back)[-1]) < 1e-4 * abs(magnetic(front)[-1])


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


def test_switcher_spatial_index_matches_exhaustive_3d_scan():
    from shapely.geometry import LineString

    from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
    from eprjphys.solvers.switcher_noise import _NoiseIndex, _scan

    layers = [
        StackupLayer("F", 0, "copper", 35e-6),
        StackupLayer("core", 1, "dielectric", 1.6e-3),
        StackupLayer("B", 2, "copper", 35e-6),
    ]
    probes = [
        TraceSegment("DATA", "F", (0, 0), (4, 0), 0.1),
        TraceSegment("CLK", "F", (0, 1), (4, 1), 0.2),
        TraceSegment("DATA", "B", (1, 1), (4, 1), 0.12),
        TraceSegment("SENSE", "F", (8, 1), (9, 1), 0.18),
    ]
    traces = [
        TraceSegment("SW", "B", (0, 0), (4, 0), 0.2),
        TraceSegment("SW", "F", (0, 0.5), (4, 0.5), 0.2),
        *probes,
    ]
    patch = CopperPolygon("SW", "F", ((7, 0), (10, 0), (10, 2), (7, 2)))
    index = _NoiseIndex(BoardGeometry("scan", stackup=layers, traces=traces, polygons=[patch]))
    for src, excluded in [(Switcher("SW"), {"CLK"}), (Switcher("SW", vin_v=12), set())]:
        expected = {}
        for t in probes:
            line = LineString([t.start_mm, t.end_mm])
            dist = min(
                np.hypot(line.distance(g), index.z[t.layer] - z) for g, z, _ in index.lines("SW")
            )
            if dist <= 0.5 and t.net not in excluded:
                score = np.log1p((0.4 / max(dist, t.width_mm)) ** 2) / np.log1p(
                    (0.8 / t.width_mm) ** 2
                )
                expected[t.net] = (
                    expected.get(t.net, 0) + line.length * score * src.vin_v / src.rise_ns
                )
        order, scores = _scan(index, src, 0.5, excluded)
        assert scores == expected
        assert order == sorted(expected, key=expected.get, reverse=True)


def test_switcher_reuses_only_identical_sections_and_drive_states(monkeypatch):
    from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
    from eprjphys.solvers import switcher_noise as noise

    board = BoardGeometry(
        "reuse",
        stackup=[StackupLayer("F", 0, "copper", 35e-6)],
        traces=[
            TraceSegment("SW", "F", (0, 0), (4, 0), 0.2),
            TraceSegment("RX", "F", (0, 1), (2, 1), 0.1),
            TraceSegment("RX", "F", (2, 1), (4, 1), 0.1),
        ],
    )
    sections, solves = [], []
    real_solve = np.linalg.solve

    def section(*args):
        sections.append(args)
        return cross_section(*args)

    def solve(*args):
        solves.append(1)
        return real_solve(*args)

    monkeypatch.setattr(noise, "cross_section", section)
    monkeypatch.setattr(np.linalg, "solve", solve)
    cfg = dict(switchers=[dict(net="SW")], victims=["RX"], harmonics=8)
    for family, expected in (("cmos", 8), ("open_drain", 16)):
        sections.clear()
        solves.clear()
        result = solve_crosstalk(board, {**cfg, "receivers": {"RX": {"family": family}}})
        victim = result["sources"][0]["victims"][0]
        assert len(sections) == 1
        assert len(solves) == expected
        assert len(victim["high"]["full"]["spectrum_mv"][0]) == 8
        if family == "cmos":
            assert victim["high"]["full"]["waves_mv"] == victim["low"]["full"]["waves_mv"]
        else:
            assert victim["high"]["full"]["waves_mv"] != victim["low"]["full"]["waves_mv"]
