"""Independent checks of plane-pair energy, local port solves and Fourier reconstruction."""

from dataclasses import replace

import numpy as np
import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    _build_gnd_mesh,
    auto_identify_gnd_noise_setup,
    decap_admittance_s,
    evaluate_crossings,
    parse_gnd_scan_config,
    reconstruct_bounce,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.return_path import scan_board_return_paths
from eprjphys.solvers.return_planes import EPS_0, MU_0, plane_inductance_matrix_h


def rect(a=0.0, b=18.0):
    return ((a, 0.0), (b, 0.0), (b, 10.0), (a, 10.0))


def stack(names, gaps_mm):
    layers = []
    for i, name in enumerate(names):
        layers.append(StackupLayer(name, i * 2, "copper", 35e-6))
        if i < len(gaps_mm):
            layers.append(
                StackupLayer(
                    f"d{i}",
                    2 * i + 1,
                    "dielectric",
                    gaps_mm[i] * 1e-3,
                    permittivity=4.0,
                    loss_tangent=0.0,
                )
            )
    return layers


def coupon():
    return BoardGeometry(
        name="slot",
        stackup=stack(["S1", "G1", "G2", "S2"], [0.15, 0.8, 0.15]),
        nets={"GND": NetInfo("GND", is_ground=True), "CLK": NetInfo("CLK", is_high_speed=True)},
        polygons=[
            CopperPolygon("GND", "G1", rect(0.0, 8.0)),
            CopperPolygon("GND", "G1", rect(10.0, 18.0)),
            CopperPolygon("GND", "G2", rect()),
        ],
        traces=[TraceSegment("CLK", "S1", (2.0, 5.0), (16.0, 5.0), 0.2)],
        vias=[Via("GND", x, 2.0, 0.3, 0.6, "G1", "G2") for x in (2.0, 16.0)]
        + [Via("CLK", 13.0, 6.0, 0.3, 0.6, "S1", "S2")],
    )


def source(**kw):
    return NoiseAggressorSpec("a", "CLK", "custom", "G1", 14.0, 5.0, **kw)


def test_six_layer_energy_gaps_rails_holes_and_loss():
    gaps = np.array([0.12, 0.18, 0.65, 0.24, 0.1]) * 1e-3
    lmat = plane_inductance_matrix_h(gaps)
    assert np.linalg.eigvalsh(lmat).min() > 0
    diff = np.diff(np.eye(6), axis=0)
    np.testing.assert_allclose(diff @ lmat @ diff.T, np.diag(MU_0 * gaps), atol=1e-22)
    assert lmat[0, 1] != 0.0
    names = ["L1", "L2", "L3", "L4", "L5", "L6"]
    board = BoardGeometry(
        name="six",
        stackup=stack(names, gaps * 1e3),
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon(net, name, rect(0.0, 9.0 if name == "L3" else 18.0))
            for name, net in zip(names, ["GND", "VCC", "GND", "VDD", "GND", "GND"], strict=True)
        ],
    )
    cfg = GndReturnScanConfig(dx_mm=1.0, max_ac_cells=10000)
    mesh = _build_gnd_mesh(board, "GND", [], {}, cfg)
    assert mesh.n_cav_nodes == 360
    pairs = mesh.planes.pairs
    assert len(pairs) == 5
    for pair, gap, area in zip(pairs, gaps, [180, 90, 90, 180, 180], strict=True):
        assert pair["capacitance_pf"] == pytest.approx(4 * EPS_0 * area * 1e6 / gap)
        assert pair["tan_delta"] == 0.0
    assert mesh.planes.port(2, 4, 4, "VDD") != mesh.planes.port(2, 4, 4, "VCC")
    # No ghost capacitance when only one conductor survives.
    bare = coupon()
    bare.polygons = bare.polygons[2:]
    bare.vias.clear()
    assert not _build_gnd_mesh(bare, "GND", [], {}, cfg).planes.pairs


def test_two_plane_differential_loop_counts_the_gap_once():
    outline = ((0.0, 0.0), (3.0, 0.0), (3.0, 1.0), (0.0, 1.0))
    b = BoardGeometry(
        name="strip",
        stackup=stack(["G1", "P"], [0.4]),
        nets={"GND": NetInfo("GND", is_ground=True), "VCC": NetInfo("VCC", is_power=True)},
        polygons=[CopperPolygon("GND", "G1", outline), CopperPolygon("VCC", "P", outline)],
    )
    cfg = GndReturnScanConfig(
        dx_mm=1.0,
        n_points=5,
        include_skin_effect=False,
        include_plane_capacitance=False,
        reference_point=("G1", 0.5, 0.5),
        aggressors=[replace(source(), x_mm=2.5, y_mm=0.5)],
        victims=[],
    )
    r = solve_gnd_return_noise_scan(b, cfg)
    last = r.impedance_component_curves["series"][2]["values"][-1]
    assert last == pytest.approx(
        2 * MU_0 * 0.4e-3 * 2 * np.pi * r.frequencies_hz[-1] * 1e3, abs=0.0001
    )


def test_mounted_decap_respects_nets_spans_and_round_trip():
    board = coupon()
    board.polygons[-1] = CopperPolygon("VCC", "G2", rect())
    board.components = [Component("C1", "1", "S1", 4.0, 4.0, footprint="0402", value="100nF")]
    board.pads = [
        Pad("C1", "1", "VCC", "S1", 4.0, 4.0, 0.5, 0.5),
        Pad("C1", "2", "GND", "S1", 5.0, 4.0, 0.5, 0.5),
    ]
    board.vias = [
        Via("VCC", 4.0, 4.0, 0.3, 0.6, "G1", "G2"),
        Via("GND", 5.0, 4.1, 0.3, 0.6, "S1", "S2"),
    ]

    def detect():
        return auto_identify_gnd_noise_setup(board).decaps[0]

    plain = detect()
    assert plain.mounting_esl_h == 0
    board.vias.append(Via("VCC", 4.0, 4.1, 0.3, 0.6, "S1", "S2"))
    near = detect()
    board.vias[-1] = replace(board.vias[-1], y_mm=6.0)
    far = detect()
    assert far.mounting_area_mm2 > near.mounting_area_mm2 > 0
    assert far.esl_h > near.esl_h > plain.esl_h
    assert far.srf_hz < near.srf_hz < plain.srf_hz
    assert far.esl_h == pytest.approx(plain.esl_h + far.mounting_esl_h)
    assert (1 / decap_admittance_s(far, far.srf_hz)).imag == pytest.approx(0, abs=1e-12)
    parsed = parse_gnd_scan_config({"decaps": [far.to_dict()]}).decaps[0]
    assert parsed.esl_h == pytest.approx(far.esl_h, abs=1e-15)
    assert parsed.power_contact == far.power_contact
    assert parsed.ground_contact == far.ground_contact


def test_local_image_port_and_single_stitch_match_fresh_remesh():
    board = coupon()
    probe = ("G1", 12.0, 5.0)
    report = scan_board_return_paths(board, field_probe=probe)
    assert report.evidence == "local_ac"
    assert len(report.layer_transitions) == 1
    assert len(report.crossings) == 2
    for crossing in report.crossings:
        row = crossing.field_result
        assert row["status"] == "compared"
        assert row["before"]["displacement_ma_per_a"] > 0
        assert row["saved_loop_nh"] > 0
        assert row["saved_transfer_mohm"] == pytest.approx(
            row["before"]["transfer_mohm"] - row["after"]["transfer_mohm"]
        )
        assert row["frequency_hz"] == 1e8
        # Rebuild from the actual extra via, preserving the original image port even
        # when the added barrel resolves the transition and removes the geometry issue.
        x, y = crossing.suggested_stitching_via_mm
        changed = replace(board, vias=[*board.vias, Via("GND", x, y, 0.3, 0.6, "G1", "G2")])
        fresh = evaluate_crossings(changed, [crossing], 1e8, probe=probe)[0]
        for key in ("loop_nh", "transfer_mohm", "displacement_ma_per_a"):
            assert row["after"][key] == pytest.approx(fresh["before"][key], rel=1e-7)
    assert scan_board_return_paths(board, field_frequency_hz=None).evidence == "geometry_only"


def test_no_invented_bridge_or_missing_displacement_return():
    b = coupon()
    b.vias = b.vias[-1:]
    b.polygons[-1] = CopperPolygon("VCC", "G2", rect())
    report = scan_board_return_paths(b)
    for c in report.crossings:
        row = c.field_result
        assert row["status"] == "baseline_only"
        assert row["before"]["displacement_ma_per_a"] == pytest.approx(1000, rel=0.001)
        assert row["before"]["reactance"] == "capacitive"
        assert "saved_loop_nh" not in row
        assert row["reason"] == "insufficient_ground_contacts"


def test_periodic_fourier_amplitude_delay_and_missing_dc():
    f = np.arange(201) * 1e6
    agg = source(fundamental_hz=1e6, current_peak_a=2.0, rise_time_ns=25.0, duty_cycle=0.25)
    t, v = reconstruct_bounce(f, np.full(len(f), 0.01), agg)
    assert v.mean() == pytest.approx(5.0)
    assert np.interp(100, t, v) == pytest.approx(20.0, abs=0.05)
    assert np.interp(700, t, v) == pytest.approx(0.0, abs=0.05)
    # Pure delay preserves the magnitude spectrum but shifts the waveform by T/8.
    _, delayed = reconstruct_bounce(f, 0.01 * np.exp(-2j * np.pi * f * 125e-9), agg)
    np.testing.assert_allclose(delayed, np.roll(v, len(t) // 8), atol=1e-10)
    _, ac = reconstruct_bounce(f[1:], np.full(len(f) - 1, 0.01), agg)
    np.testing.assert_allclose(ac, v - 5.0, atol=1e-10)
    _, tone = reconstruct_bounce(f, np.full(len(f), 0.01j), replace(agg, waveform="single_tone"))
    assert tone[len(tone) // 4] == pytest.approx(-20.0)
    with pytest.raises(ValueError, match="out_of_band"):
        reconstruct_bounce(f[:4], f[:4], replace(agg, fundamental_hz=5e6))


def test_underdamped_response_and_scan_ranking():
    f = np.arange(301) * 1e6
    s = 2j * np.pi * f
    wn = 2 * np.pi * 25e6
    # Causal second-order bandpass with a brief ringing response after each edge.
    z = 0.05 * (s / wn) / (1 + 0.1 * (s / wn) + (s / wn) ** 2)
    agg = source(fundamental_hz=1e6, current_peak_a=1.0, rise_time_ns=1.0)
    t, v = reconstruct_bounce(f, z, agg)
    assert np.interp(10, t, v) > 30 and np.interp(30, t, v) < -25
    assert abs(np.interp(210, t, v)) < 0.3 * np.interp(10, t, v)
    scan = solve_gnd_return_noise_scan(
        coupon(),
        GndReturnScanConfig(
            dx_mm=0.5,
            n_points=11,
            cursor_freq_hz=100e6,
            aggressors=[agg],
            victims=[NoiseVictimSpec("b", "ADC", "custom", "G1", 13.0, 4.0)],
            reference_point=("G1", 2.0, 2.0),
        ),
    )
    wave = scan.time_domain["waveforms"][0]
    assert scan.summary["peak_victim_gnd_noise_mv"] == pytest.approx(
        max(map(abs, wave["v_bounce_mv"])), abs=0.00051
    )
    assert scan.coupling_matrix[0]["peak_method"] == "periodic_irfft"
    assert scan.local_returns[0]["status"] == "compared"
    assert scan.local_returns[0]["frequency_hz"] == pytest.approx(1e8)
    assert scan.to_dict()["curves"]["transfer_z"]["complex_pairs"][0]["imag_mohm"][-1] != 0.0
