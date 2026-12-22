from dataclasses import replace

import numpy as np
import pytest

from eprjphys.solvers.si_via_ladder import ViaSpec, backdrill, via_scattering, via_summary


def test_stub_notch_and_bridge():
    via = ViaSpec(spans_mm=(0.3,), stub_mm=2.0, returns_mm=(0.75,))
    f0 = via_summary(via)["resonance_hz"]
    f = np.linspace(0.8 * f0, 1.2 * f0, 201)
    dip = abs(via_scattering(f, via)[:, 1, 0])
    assert abs(f[dip.argmin()] / f0 - 1) < 0.05
    assert min(dip) < 0.1
    assert abs(via_scattering(f, backdrill(via))[100, 1, 0]) > 0.5
    assert via_summary(ViaSpec())["warnings"] and not via_summary(via)["warnings"]


def test_return_cage_includes_ground_pins_once():
    from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, Via
    from eprjphys.solvers.si_via_ladder import via_from_board

    v = Via("D", 0, 0, 0.3, 0.6, "F", "B")
    board = BoardGeometry(
        "pin",
        stackup=[StackupLayer("F", 0, "copper", 35e-6), StackupLayer("B", 1, "copper", 35e-6)],
        vias=[v, Via("GND", 1, 0, 0.3, 0.6, "F", "B", is_tht_pad=True)],
        pads=[
            Pad("J1", str(i), "GND", "F", i, 0, 0.5, 0.5, drill_mm=0.2, plated=i != 3)
            for i in range(1, 5)
        ],
    )
    assert via_from_board(board, v, "F", "B").returns_mm == (1, 2)


def test_loaded_stub_uses_position_and_the_same_passive_tap_in_export():
    from eprjphys.solvers.si_channel import lane_scattering
    from eprjphys.solvers.si_export import compact_spice
    from eprjphys.solvers.si_route import Lane
    from eprjphys.solvers.si_via_ladder import via_elements

    via = ViaSpec(
        spans_mm=(0.4,),
        stub_mm=2.0,
        antipad_mm=0.9,
        returns_mm=(1.0,) * 4,
        stub_planes_mm=(0.235, 2.0),
        stub_tan_delta=0.018,
    )
    summary = via_summary(via)
    loads = summary["stub_loads"]["exit"]
    assert [r["offset_mm"] for r in loads] == [0.235, 2]
    assert loads[0]["tan_delta"] == pytest.approx(via.stub_tan_delta)
    assert 0 < loads[1]["tan_delta"] < via.stub_tan_delta
    buried = via_summary(replace(via, stub_tip_er=via.er))
    assert buried["stub_loads"]["exit"][1]["tan_delta"] == pytest.approx(via.stub_tan_delta)
    assert buried["stub_loads"]["exit"][1]["capacitance_f"] > loads[1]["capacitance_f"]
    assert summary["stub_lines"]["exit"]["return_radius_mm"] == pytest.approx(2**0.25)
    assert all(0 < r["capacitance_f"] < summary["pad_capacitance_f"] for r in loads)
    f0 = summary["resonance_hz"]
    assert 13.5e9 < f0 < 14.8e9
    assert f0 < via_summary(replace(via, stub_planes_mm=(2.0,)))["resonance_hz"]
    assert (
        via_summary(replace(via, stub_planes_mm=(2.0,)))["resonance_hz"]
        < via_summary(replace(via, stub_planes_mm=(0.235,)))["resonance_hz"]
    )
    f = np.linspace(0, 20e9, 401)
    lane = Lane(("D",), [via_elements(via)], 0, [], [], [])
    s = via_scattering(f, via)
    np.testing.assert_allclose(via_scattering(f[10], via), s[10])
    np.testing.assert_allclose(lane_scattering(f, lane), s, atol=1e-12)
    assert np.max(np.linalg.svd(s, compute_uv=False)) <= 1 + 1e-10
    assert f[np.argmin(abs(s[:, 1, 0]))] == pytest.approx(f0, rel=0.02)
    assert np.allclose(s[:, 1, 0], s[:, 0, 1])
    lib, error = compact_spice(lane, f[:181])
    assert ".subckt" in lib.lower() and error < 0.2
    cut = backdrill(via)
    assert not via_summary(cut)["stub_loads"]
    assert via_summary(cut)["resonance_hz"] is None
    np.testing.assert_allclose(
        via_scattering(f, cut), via_scattering(f, replace(via, stub_mm=0, stub_planes_mm=()))
    )


def test_exported_fringe_relaxation_is_positive_and_matches_channel():
    from eprjphys.solvers.si_channel import chain_abcd
    from eprjphys.solvers.si_export import _Circuit

    freq = np.r_[0.0, np.geomspace(1e4, 50e9, 201)]
    circuit = _Circuit(freq, 10)
    cap, loss = 5e-14, 0.018
    y = circuit.fringe("input", cap, loss)[:, 1, 0]
    ref = chain_abcd(freq, [("fringe", (cap, loss))])[:, 1, 0]
    assert np.all(y.real >= 0) and y[0] == 0
    assert all(float(line.split()[-1]) > 0 for line in circuit.lines)
    np.testing.assert_allclose(y, ref, rtol=0.001)


@pytest.mark.parametrize("offsets", [(0,), (-1,), (1, 1), (2, 1), (2.1,), (np.nan,)])
def test_stub_plane_outside_or_duplicated(offsets):
    with pytest.raises(ValueError, match="Stub planes"):
        ViaSpec(stub_mm=2.0, stub_planes_mm=offsets)


def test_board_planes_require_local_copper_and_reverse_with_the_route():
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, Via
    from eprjphys.solvers.si_via_ladder import via_from_board

    stack = []
    for name, gap in (("L1", 0), ("G1", 0.2), ("L3", 0.2), ("G2", 0.2), ("G3", 1.765)):
        if gap:
            stack.append(
                StackupLayer(
                    "D" + name,
                    len(stack),
                    "dielectric",
                    gap * 1e-3,
                    permittivity=4.2,
                    loss_tangent=0.018,
                )
            )
        stack.append(StackupLayer(name, len(stack), "copper", 35e-6))
    v = Via("D", 0, 0, 0.25, 0.5, "L1", "G3")
    outline = ((-2, -2), (2, -2), (2, 2), (-2, 2))
    hole = tuple((0.45 * np.cos(t), 0.45 * np.sin(t)) for t in np.arange(64) * np.pi / 32)
    board = BoardGeometry(
        "multilayer",
        stackup=stack,
        vias=[v],
        polygons=[CopperPolygon("GND", name, outline, (hole,)) for name in ("G1", "G2", "G3")],
    )
    forward = via_from_board(board, v, "L1", "L3", antipad_mm=0.9)
    reverse = via_from_board(board, v, "L3", "L1", antipad_mm=0.9)
    measured = via_from_board(board, v, "L1", "L3")
    assert measured.antipad_mm == pytest.approx(0.9)
    assert measured.stub_planes_mm == forward.stub_planes_mm
    assert via_from_board(board, v, "L1", "L3", antipad_mm=0.8).stub_planes_mm == ()
    # A ground barrel joining G1 and G2 does not have to extend to the L1 pad.
    # A lower-only barrel and a via outside the reference copper are not returns.
    cage = [Via("GND", x, y, 0.25, 0.5, "G1", "G3") for x, y in [(1, 0), (-1, 0), (0, 1), (0, -1)]]
    cage.extend(
        [
            Via("GND", 1.5, 0, 0.25, 0.5, "G2", "G3"),
            Via("GND", 2.8, 0, 0.25, 0.5, "G1", "G3"),
        ]
    )
    bridged = via_from_board(replace(board, vias=[v, *cage]), v, "L1", "L3")
    assert bridged.returns_mm == (1.0,) * 4
    local = via_from_board(replace(board, vias=[v, *cage[:-1]]), v, "L1", "L3")
    assert bridged.stub_return_radius_mm == local.stub_return_radius_mm
    regular = via_from_board(replace(board, vias=[v, *cage[:4]]), v, "L1", "L3")
    assert regular.stub_return_radius_mm == pytest.approx(2**0.25)
    one_side = via_from_board(replace(board, vias=[v, cage[0], cage[2]]), v, "L1", "L3")
    assert one_side.stub_return_radius_mm == pytest.approx(0.45)
    assert not via_summary(bridged)["warnings"]
    freq_ghz = np.arange(0.5, 20.1, 0.5)
    s21 = via_scattering(freq_ghz * 1e9, bridged)[:, 1, 0]
    assert freq_ghz[np.argmin(abs(s21))] == pytest.approx(
        via_summary(bridged)["resonance_hz"] * 1e-9, abs=0.5
    )
    assert forward.stub_planes_mm == pytest.approx((0.235, 2.035))
    assert reverse.entry_stub_planes_mm == forward.stub_planes_mm
    assert not forward.entry_stub_planes_mm and not reverse.stub_planes_mm
    freq = np.linspace(0, 18e9, 91)
    np.testing.assert_allclose(
        via_scattering(freq, forward), via_scattering(freq, reverse)[:, ::-1, ::-1], atol=1e-10
    )
    cut = via_from_board(board, v, "L1", "L3", "G2", antipad_mm=0.9)
    assert cut.stub_planes_mm == pytest.approx((0.235,))
    board.polygons.pop()
    assert via_from_board(board, v, "L1", "L3", antipad_mm=0.9).stub_planes_mm == pytest.approx(
        (0.235,)
    )
