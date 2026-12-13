import numpy as np
import pytest

from eprjphys.solvers.pdn_ac import cavity_frequency_hz, mask_verdict, smith_target
from eprjphys.solvers.pdn_transient import closed_loop, scope_filter, step_response


def test_target_cavity_and_mask():
    z, hz = smith_target([50, 40], -10, 5, 2, 10)
    assert z == pytest.approx(0.0175)
    assert hz == pytest.approx(5e6 / np.pi)
    assert cavity_frequency_hz(0.1, 0.1, 4) == pytest.approx(749481145.0)
    result = mask_verdict(
        np.array([1, 10, 100]), np.array([100, 0.1, 0.2]), [[1, 0.1], [100, 0.4]], 10
    )
    assert result["margin_db"] == pytest.approx(6.0205999)


def test_step_filter_low_and_high_limits():
    assert 20 * np.log10(abs(scope_filter(2e7))) == pytest.approx(-3.0102999566)
    assert closed_loop(0, 0.05, 1e5, 60, 0.01) == pytest.approx(0.01)
    assert closed_loop(1e10, 0.05, 1e5, 60, 0.01) == pytest.approx(0.05)
    f = np.geomspace(10, 1e9, 100)
    out = step_response(f, np.full_like(f, 0.01), 2, 2, 1e5, load_line_ohm=0.01)
    assert out["full"]["undershoot_mv"] == pytest.approx(20, abs=1e-6)
    result = step_response(f, 2j * np.pi * f * 1e-9, 1, 100, 1e4)
    assert result["full"]["undershoot_mv"] == pytest.approx(100, rel=0.15)
