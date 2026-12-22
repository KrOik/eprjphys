import numpy as np
import pytest

from eprjphys.solvers.si_channel import analyze_channel, lane_scattering, prbs7
from eprjphys.solvers.si_line_rlgc import ROUGHNESS, LineSpec, djordjevic_sarkar, series_shunt
from eprjphys.solvers.si_route import Lane
from eprjphys.solvers.si_via_ladder import ViaSpec, via_elements


@pytest.mark.parametrize("roughness", ROUGHNESS)
@pytest.mark.parametrize("model", ["huray", "groisse", "hammerstad"])
def test_dc_to_25ghz_passivity_and_time(roughness, model):
    f = np.linspace(0, 25e9, 2049)
    line = LineSpec(45, roughness=roughness, roughness_model=model)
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


@pytest.mark.parametrize("model", ["groisse", "hammerstad"])
def test_rms_loss_law_and_causal_reactance(model):
    from scipy.integrate import quad

    from eprjphys.solvers.si_line_rlgc import MU0, RHO

    f = np.array([0, 1e7, 1e9, 10e9, 100e9])
    line = LineSpec(40, roughness_model=model, rq_um=0.7)
    smooth, _ = series_shunt(f, LineSpec(40, roughness="smooth"))
    z, _ = series_shunt(f, line)
    np.testing.assert_array_equal(
        series_shunt(f, LineSpec(40, roughness_model=model, rq_um=0))[0], smooth
    )
    assert z[0] == smooth[0]

    def resistance(freq):
        delta = np.sqrt(RHO / (np.pi * freq * MU0))
        ratio = 0.7e-6 / delta
        k = (
            np.exp(-((0.5 / ratio) ** 1.6))
            if model == "groisse"
            else 2 / np.pi * np.arctan(1.4 * ratio**2)
        )
        return k * RHO / delta * 1e3 / (line.width_mm + line.t_mm)

    np.testing.assert_allclose((z - smooth).real[1:], resistance(f[1:]), atol=1e-10)
    # Independent dispersion integral on a logarithmic frequency axis.
    ref = f[3]
    expected = (
        quad(
            lambda u: (resistance(ref * np.exp(u)) - resistance(ref * np.exp(-u))) / np.sinh(u),
            0,
            60,
        )[0]
        / np.pi
    )
    assert (z[3] - smooth[3]).imag == pytest.approx(expected, rel=1e-7)
    assert series_shunt(ref, line)[0] == pytest.approx(z[3])


@pytest.mark.parametrize(
    "model,rq",
    [("unknown", None), ("huray", 1), ("groisse", -1), ("hammerstad", np.nan), ("groisse", True)],
)
def test_invalid_roughness(model, rq):
    with pytest.raises(ValueError):
        LineSpec(10, roughness_model=model, rq_um=rq)


@pytest.mark.parametrize("field", ["width_mm", "t_mm", "h_mm", "er", "z0_ohm", "length_mm"])
@pytest.mark.parametrize("invalid", [np.nan, np.inf])
def test_nonfinite_rlgc_geometry(field, invalid):
    with pytest.raises(ValueError):
        LineSpec(**{"length_mm": 10, field: invalid})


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
