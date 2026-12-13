import numpy as np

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
