import math

import pytest

from eprjphys.solvers.fab_tolerance import fab_band
from eprjphys.solvers.impedance import LayerTransmissionGeometry


def test_window_and_etch():
    g = LayerTransmissionGeometry("F.Cu", "microstrip", 0.035, 0.15, 4.2)
    target = g.coupled(0.2, 0.15)[2]
    band = fab_band(g, 0.2, target, gap_mm=0.15, tolerance_pct=1)
    assert band["delta_ohm"]["w"] == pytest.approx(
        (g.coupled(0.22, 0.13)[2] - g.coupled(0.18, 0.17)[2]) / 2
    )
    assert band["status"] == "band_leaves"
    assert band["wc_ohm"] >= band["rss_ohm"] == math.hypot(*band["delta_ohm"].values())
    assert fab_band(g, 0.2, 1)["status"] == "nominal_outside"
    assert fab_band(g, 0.2, g.z0(0.2)[0], tolerance_pct=50)["status"] == "inside"
