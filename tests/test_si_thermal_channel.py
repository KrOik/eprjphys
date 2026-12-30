"""Independent benchmarks for temperature-aware causal channel loss & PRBS eye closure."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_transient import SwitchingWeights
from eprjphys.solvers.multiphysics_core import copper_resistivity
from eprjphys.solvers.si_line_rlgc import LineSpec, series_shunt
from eprjphys.solvers.si_thermal_channel import solve_channel_thermal_corners

_CMOS_50 = """
[IBIS Ver] 7.2
[Component] DRV_M
[Model] CMOS_Z
Model_type Output
C_comp  0.0pF  0.0pF  0.0pF
[Voltage Range] 3.0V 2.7V 3.3V
[Pullup]
-1.0  0.0204124145  0.02  0.02
 0.0  0.0           0.0   0.0
 3.0 -0.0612372436 -0.06 -0.06
 4.0 -0.0816496581 -0.08 -0.08
[Pulldown]
-1.0 -0.0204124145 -0.02 -0.02
 0.0  0.0           0.0   0.0
 3.0  0.0612372436  0.06  0.06
 4.0  0.0816496581  0.08  0.08
[Ramp]
dV/dt_r 1.8/0.05n  1.5/0.08n  2.0/0.04n
dV/dt_f 1.8/0.05n  1.5/0.08n  2.0/0.04n
R_load  50ohm
"""


def test_linespec_temp_c_backward_compatible_and_skin_scaling():
    f_hz = np.array([1e6, 1e9, 5e9])
    s_default = LineSpec(
        length_mm=100.0, width_mm=0.15, t_mm=0.035, tan_delta=0.0, roughness="smooth"
    )
    s_20 = LineSpec(
        length_mm=100.0, width_mm=0.15, t_mm=0.035, tan_delta=0.0, roughness="smooth", temp_c=20.0
    )
    z0, y0 = series_shunt(f_hz, s_default)
    z20, y20 = series_shunt(f_hz, s_20)
    assert np.array_equal(z0, z20)
    assert np.array_equal(y0, y20)

    s_105 = LineSpec(
        length_mm=100.0, width_mm=0.15, t_mm=0.035, tan_delta=0.0, roughness="smooth", temp_c=105.0
    )
    z105, _ = series_shunt(f_hz, s_105)
    # At 5 GHz (deep skin effect), R scales as sqrt(rho(T)/rho(20)).
    ratio_expected = math.sqrt(copper_resistivity(105.0) / copper_resistivity(20.0))
    ratio_actual = float(z105[-1].real / z20[-1].real)
    assert math.isclose(ratio_actual, ratio_expected, rel_tol=0.02)


def test_channel_thermal_corners_il_and_eye_degrade_monotonically():
    spec = LineSpec(
        length_mm=220.0,
        z0_ohm=50.0,
        eps_eff=3.2,
        width_mm=0.11,
        t_mm=0.018,
        tan_delta=0.020,
        roughness="standard_ed",
    )
    f_hz = np.geomspace(1e7, 1e10, 40)
    doc = parse_ibis(_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    wr = SwitchingWeights(
        times_s=np.array([0.0, 50e-12]),
        k_pullup=np.array([0.0, 1.0]),
        k_pulldown=np.array([1.0, 0.0]),
        edge="rising",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )
    wf = SwitchingWeights(
        times_s=np.array([0.0, 50e-12]),
        k_pullup=np.array([1.0, 0.0]),
        k_pulldown=np.array([0.0, 1.0]),
        edge="falling",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )
    res = solve_channel_thermal_corners(
        spec,
        f_hz,
        temps_c=(25.0, 65.0, 105.0),
        tan_delta_temp_coeff_per_k=0.002,
        ibis_driver=driver,
        bit_rate_gbps=1.5,
        n_bits=30,
        warmup_bits=5,
        samples_per_ui=24,
        w_rise=wr,
        w_fall=wf,
    )
    assert res["max_passivity_sv"] <= 1.0 + 1e-10
    assert res["provenance"]["conservation"]["passed"] is True
    ils = [c["il_at_fmax_db"] for c in res["corners"]]
    assert ils[0] > ils[1] > ils[2]
    eyes = [c["eye_height_v"] for c in res["corners"]]
    assert eyes[0] > eyes[1] > eyes[2]
    assert res["eye_height_degradation_pct"] > 0.0
