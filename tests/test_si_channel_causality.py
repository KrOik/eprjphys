import numpy as np
import pytest

from eprjphys.solvers.si_channel import analyze_channel, lane_scattering, prbs7
from eprjphys.solvers.si_line_rlgc import ROUGHNESS, LineSpec, djordjevic_sarkar, series_shunt
from eprjphys.solvers.si_route import Lane
from eprjphys.solvers.si_via_ladder import ViaSpec, via_elements


@pytest.mark.parametrize("roughness", ROUGHNESS)
def test_dc_to_25ghz_passivity_and_time(roughness):
    f = np.linspace(0, 25e9, 2049)
    line = LineSpec(45, roughness=roughness)
    assert djordjevic_sarkar(1e9, 4, 0.02) == pytest.approx(4 - 0.08j)
    z, y = series_shunt(f, line)
    assert min(z.real) > 0 and min(y.real) >= 0
    via = ViaSpec(spans_mm=(0.2, 0.4), stub_mm=1.7, returns_mm=(0.9, 1.1), pair_pitch_mm=0.8)
    modes = [
        [
            ("line", line),
            ("block", 100e-9),
            ("tap", [("line", LineSpec(5)), ("cap", 0.3e-12)]),
            *via_elements(via, m),
            ("line", line),
        ]
        for m in (-1, 1)
    ]
    lane = Lane(("A_P", "A_N"), modes, 8.0, [], [], [])
    s = lane_scattering(f, lane)
    assert np.linalg.eigvalsh(np.eye(4) - s.conj().transpose(0, 2, 1) @ s).min() > -1e-9
    result = analyze_channel(lane, points=len(f), f_max_hz=f[-1])
    t = result["tdr"]
    early = np.array(t["time_ps"]) < t["flight_ps"]
    assert abs(np.array(t["step"])[early]).max() < 1e-3
    assert t["precursor_ratio"] < 0.01
    assert np.max(abs(np.asarray(result["spectrum"]["scd21"]))) > 0.01
    assert sum(prbs7()) == 64


def test_matched_line_eye():
    lane = Lane(
        ("CLK",), [[("line", LineSpec(20, tan_delta=0, roughness="smooth"))]], 0, [], [], []
    )
    result = analyze_channel(lane)
    assert result["eye"]["height_mv"] > 600
    assert result["eye"]["width_ui"] > 0.5
    assert np.max(abs(np.asarray(result["tdr"]["z_ohm"]) - 50)) < 2


def test_closed_eye_and_integer_delay():
    from eprjphys.core.interface_profiles import GENERIC
    from eprjphys.solvers.si_channel import _eye

    f = np.linspace(0, 20e9, 1025)
    closed = _eye(f, np.zeros_like(f, complex), GENERIC)
    assert closed["height_mv"] == closed["width_ui"] == 0
    ui = 1e-9 / GENERIC.rate_gbps
    delayed = _eye(f, np.exp(-2j * np.pi * f * 3.3 * ui), GENERIC)
    assert delayed["height_mv"] > 0.7 * GENERIC.swing_mv
