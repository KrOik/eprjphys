"""Tests for power-aware IBIS SSN & rail-bounce solver."""

from __future__ import annotations

from eprjphys.solvers.ibis_ssn_bounce import simulate_ibis_ssn_bounce

_SSN_IBS = """
[IBIS Ver] 7.2
[File Name] ssn_cmos.ibs
[Component] BUS_DRV
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     D0          IO_DRV     NA    NA    NA

[Model] IO_DRV
Model_type Output
C_comp  1.0pF  0.8pF  1.2pF
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
-1.0  0.05   0.04   0.06
 0.0  0.0    0.0    0.0
 3.3 -0.165 -0.14  -0.19
 4.3 -0.215 -0.18  -0.25
[Pulldown]
-1.0 -0.05  -0.04  -0.06
 0.0  0.0    0.0    0.0
 3.3  0.165  0.14   0.19
 4.3  0.215  0.18   0.25
[Ramp]
dV/dt_r 1.98/0.25n  1.8/0.35n  2.16/0.2n
dV/dt_f 1.98/0.25n  1.8/0.35n  2.16/0.2n
R_load  50ohm
"""


def test_zero_parasitics_gives_zero_bounce_and_glitch() -> None:
    res = simulate_ibis_ssn_bounce(
        _SSN_IBS,
        n_aggressors=8,
        edge="falling",
        victim_state="low",
        r_vdd_ohm=0.0,
        l_vdd_nh=0.0,
        r_gnd_ohm=0.0,
        l_gnd_nh=0.0,
        c_pkg_nf=0.0,
    )
    assert res["max_kcl_residual_a"] < 1e-9
    assert res["max_gnd_bounce_v"] < 1e-12
    assert res["max_vdd_droop_v"] < 1e-12
    assert res["quiet_victim_peak_glitch_v"] < 1e-12
    assert res["confidence_level"] == "screen_only"


def test_ssn_scales_with_aggressors_inductance_and_decap() -> None:
    r1 = simulate_ibis_ssn_bounce(_SSN_IBS, n_aggressors=1, r_gnd_ohm=0.05, l_gnd_nh=2.0)
    r4 = simulate_ibis_ssn_bounce(_SSN_IBS, n_aggressors=4, r_gnd_ohm=0.05, l_gnd_nh=2.0)
    r8 = simulate_ibis_ssn_bounce(_SSN_IBS, n_aggressors=8, r_gnd_ohm=0.05, l_gnd_nh=2.0)
    r8_hi_l = simulate_ibis_ssn_bounce(_SSN_IBS, n_aggressors=8, r_gnd_ohm=0.05, l_gnd_nh=5.0)
    r8_decap = simulate_ibis_ssn_bounce(
        _SSN_IBS, n_aggressors=8, r_gnd_ohm=0.05, l_gnd_nh=5.0, c_pkg_nf=2.0
    )

    for res in (r1, r4, r8, r8_hi_l, r8_decap):
        assert res["max_kcl_residual_a"] < 1e-9
        assert res["provenance"]["conservation"]["passed"] is True

    assert r1["max_gnd_bounce_v"] < r4["max_gnd_bounce_v"] < r8["max_gnd_bounce_v"]
    assert (
        r1["quiet_victim_peak_glitch_v"]
        < r4["quiet_victim_peak_glitch_v"]
        < r8["quiet_victim_peak_glitch_v"]
    )
    assert r8_hi_l["max_gnd_bounce_v"] > r8["max_gnd_bounce_v"]
    assert r8_decap["max_gnd_bounce_v"] < r8_hi_l["max_gnd_bounce_v"]
