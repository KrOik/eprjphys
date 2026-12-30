"""Independent verification for coupled Z0 + 2D AC electro-thermal trace co-sizing."""

from __future__ import annotations

import math

from eprjphys.solvers.trace_cosizing import solve_trace_impedance_thermal_cosize


def test_trace_cosizing_50ohm_high_current_microstrip():
    res = solve_trace_impedance_thermal_cosize(
        target_z0_ohm=50.0,
        current_rms_a=3.5,
        frequency_hz=1.0e7,
        max_delta_t_k=30.0,
        topology="microstrip",
        dielectric_h_candidates_mm=(0.10, 0.25, 0.60, 1.20),
        copper_oz_candidates=(0.5, 1.0, 2.0),
        cells_per_skin=3.0,
    )
    assert res["total_candidates"] >= 6
    assert res["recommended"] is not None
    rec = res["recommended"]
    assert math.isclose(rec["achieved_z0_ohm"], 50.0, rel_tol=0.01)
    assert rec["delta_t_k"] <= 30.0
    assert rec["thermal_balance_rel"] < 1e-6

    # For fixed copper oz, thicker dielectric forces wider 50 Ohm trace and strictly lower dT.
    oz1 = [
        c for c in res["all_candidates"] if c["copper_oz"] == 1.0 and not c["thermal_runaway"]
    ]
    oz1.sort(key=lambda c: c["dielectric_h_mm"])
    assert len(oz1) >= 2
    assert oz1[-1]["trace_width_mm"] > oz1[0]["trace_width_mm"]
    assert oz1[-1]["delta_t_k"] < oz1[0]["delta_t_k"]
    assert res["provenance"]["conservation"]["passed"] is True
