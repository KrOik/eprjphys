import numpy as np
import pytest

from eprjphys.core.component_models import CapacitorModelSpec, load_library, save_library
from eprjphys.core.spice_passive import DiodeModel, parse_spice
from eprjphys.core.touchstone import parse_touchstone, read_touchstone, write_touchstone


def test_cap_derating_and_library(tmp_path):
    cap = CapacitorModelSpec(1e-6, 10, "X7R", "K", bias_curve=[[0, 1], [1, 0.6]], hours=100)
    save_library(tmp_path / "parts.yaml", [], {"C1": cap})
    assert load_library(tmp_path / "parts.yaml")[1]["C1"] == cap
    out = cap.derate(5, 125)
    assert out["effective_f"] == pytest.approx(1e-6 * 0.8 * 0.85 * 0.96 * 0.9, abs=1e-18)
    assert out["srf_hz"] == pytest.approx(1 / (2 * np.pi * np.sqrt(cap.esl_h * out["effective_f"])))


def test_safe_nested_spice():
    net = parse_spice("""
.param r0=10m
.subckt outer a b
Xc a x inner cap=2u
Vprobe x b 0
.ends
.subckt inner p n params: cap=1u
C1 p n {cap / 2} Rser={2*r0} Lser=500p
.ends
""")
    f = np.geomspace(1e3, 1e8, 101)
    s = 2j * np.pi * f
    np.testing.assert_allclose(net.impedance(f), 0.02 + 500e-12 * s + 1 / (s * 1e-6), rtol=1e-10)
    assert net.fit(f)["nominal_f"] == pytest.approx(1e-6)
    for unsafe in (
        ".include other.lib",
        "Q1 a b c gain",
        "E1 1 0 a b 1",
        "V1 1 0 1",
        "R1 1 0 {x()}",
    ):
        with pytest.raises(ValueError):
            parse_spice(unsafe)


def test_shockley():
    diode = parse_spice(".model clamp D(IS=1p N=1.2 RS=.02 TT=5n CJO=20p)").models["clamp"]
    voltage, r, c = diode.point(0.4)
    assert diode.current(voltage) == pytest.approx(0.4, abs=1e-11)
    assert c > 20e-12
    assert diode.impedance(0, 0.4) == pytest.approx(r)
    with pytest.raises(ValueError, match="DISCONNECTED"):
        DiodeModel().point(-0.001)


def test_touchstone(tmp_path):
    ts = parse_touchstone(
        """! Port[1] = BGA Ball
! Port[2] = Die bump
# Hz Z RI R 1
1 3 0 2 0 1 0 4 0
2 3 0 2 0 1 0 4 0
""",
        2,
    )
    np.testing.assert_allclose(ts.die_impedance([1, 1.5, 2], [1.0, 1.0, 1.0]), 3.5)
    for kind in ("S", "Y", "Z"):
        p = tmp_path / f"chip.{kind}2p"
        write_touchstone(p, ts, kind)
        again = read_touchstone(p)
        np.testing.assert_allclose(ts.z, again.z, rtol=1e-12)
    test = parse_touchstone("# MHz S DB R 50\n1 -6.02059991328 0")
    assert test.z[0, 0, 0] == pytest.approx(150)


def test_die_probe_multiple_balls_and_short():
    from eprjphys.core.touchstone import Touchstone

    f = np.array([1.0, 2.0, 3.0, 4.0])
    z = np.array([np.diag([3, 6, 2, 7]) + x * np.outer([1, 1, 3, 2], [1, 1, 3, 2]) for x in f])
    pkg = Touchstone(f, z, ["BGA1", "DIE", "GND", "BGA2"])
    board = np.tile([[1.0, 0.2], [0.2, 1.0]], (len(f), 1, 1))
    actual = pkg.die_impedance(f, board)
    for i, row in enumerate(z):
        idx = [0, 3, 2]
        sub = row[np.ix_(idx, idx)].copy()
        sub[:2, :2] += board[i]
        assert actual[i] == pytest.approx(
            row[1, 1] - row[1, idx] @ np.linalg.solve(sub, row[idx, 1])
        )
    with pytest.raises(ValueError):
        pkg.die_impedance(f, board[:, :1, :1])
