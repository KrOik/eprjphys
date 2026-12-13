import base64
import io
import zipfile
from pathlib import Path

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.core.interface_profiles import GENERIC
from eprjphys.core.touchstone import parse_touchstone
from eprjphys.solvers.si_channel import lane_scattering
from eprjphys.solvers.si_export import export_bus, touchstone
from eprjphys.solvers.si_route import build_lane

DEMO = Path(__file__).parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


@pytest.mark.parametrize("version", ["1.1", "2.0"])
def test_bus_and_spice(version):
    board = load_board(DEMO)
    lanes = [build_lane(board, ["USB_D+_PA12", "USB_D-_PA11"]), build_lane(board, "USB_D+_PA12")]
    f = np.linspace(0, 25e9, 257)
    bundle = export_bus(lanes, [GENERIC] * 2, f, version=version)
    assert max(row["max_error_db"] for row in bundle["fidelity"]) < 0.2
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(bundle["zip_base64"]))) as z:
        bus = z.read("bus.lib")
        assert b".subckt bus p1 p2 p3 p4 p5 p6" in bus
        assert b"X1 p1 p2 p3 p4 ch1_lane" in bus and b"X2 p5 p6 ch2_lane" in bus
        assert b".subckt cell" not in bus
        assert b".subckt lane" in z.read("lane1/lane.lib")
        assert b".tran" in z.read("lane2/ngspice_eye.cir")
        assert b".ac" in z.read("lane1/xyce_ac.cir")
        for path, n in [("bus.s6p", 6), ("lane1/channel.s4p", 4), ("lane2/channel.s2p", 2)]:
            freq, s = parse_touchstone(z.read(path).decode(), n, scattering_ref=50)
            np.testing.assert_allclose(freq, f)
            expected = lane_scattering(f, lanes[1 if n == 2 else 0])
            np.testing.assert_allclose(s[:, : min(n, 4), : min(n, 4)], expected, atol=1e-10)


def test_external_through_and_cable():
    f = np.linspace(0, 5e9, 65)
    lane = build_lane(load_board(DEMO), "USB_D+_PA12")
    network = touchstone(f, np.tile([[0, 1], [1, 0]], (len(f), 1, 1)), ["a", "b"])
    expected = lane_scattering(f, lane)
    actual = lane_scattering(f, lane, connector_ends=[dict(touchstone=network), dict(loss_db=3)])
    np.testing.assert_allclose(abs(actual[:, 1, 0]), abs(expected[:, 1, 0]) * 10 ** (-3 / 20))
