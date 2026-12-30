"""Independent benchmarks for board-level coupled nonlinear IBIS crosstalk."""

from __future__ import annotations

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_transient import solve_board_ibis_coupled_transient

_LINEAR_CMOS_50 = """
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


def _make_coupled_microstrip_board(gap_mm: float) -> BoardGeometry:
    stackup = [
        StackupLayer(
            name="TopLayer", index=0, kind="copper", thickness_m=35e-6, material="copper"
        ),
        StackupLayer(
            name="Diel1", index=1, kind="dielectric", thickness_m=0.2e-3, material="fr4",
            permittivity=4.2,
        ),
        StackupLayer(
            name="Inner1", index=2, kind="copper", thickness_m=35e-6, material="copper"
        ),
    ]
    outline = BoardOutline(exterior_mm=[(0, 0), (80, 0), (80, 20), (0, 20)])
    gnd = CopperPolygon(
        layer="Inner1", net="GND", exterior_mm=[(0, 0), (80, 0), (80, 20), (0, 20)]
    )
    w = 0.25
    pitch = w + gap_mm
    traces = [
        TraceSegment(
            net="AGG", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(65.0, 10.0), width_mm=w
        ),
        TraceSegment(
            net="VIC",
            layer="TopLayer",
            start_mm=(5.0, 10.0 + pitch),
            end_mm=(65.0, 10.0 + pitch),
            width_mm=w,
        ),
        TraceSegment(
            net="FAR", layer="TopLayer", start_mm=(5.0, 18.0), end_mm=(20.0, 18.0), width_mm=w
        ),
    ]
    return BoardGeometry(
        name="coupled_pair",
        stackup=stackup,
        outline=outline,
        polygons=[gnd],
        traces=traces,
    )


def test_board_coupled_ibis_crosstalk_gap_monotonic_and_kcl():
    doc = parse_ibis(_LINEAR_CMOS_50)
    b_tight = _make_coupled_microstrip_board(gap_mm=0.15)
    b_wide = _make_coupled_microstrip_board(gap_mm=0.60)
    r_tight = solve_board_ibis_coupled_transient(
        b_tight, "AGG", "VIC", doc, model_name="CMOS_Z", load_ohm=50.0, victim_mode="quiet_low"
    )
    r_wide = solve_board_ibis_coupled_transient(
        b_wide, "AGG", "VIC", doc, model_name="CMOS_Z", load_ohm=50.0, victim_mode="quiet_low"
    )
    assert r_tight["z0_even_ohm"] > r_tight["z0_odd_ohm"]
    assert r_tight["max_kcl_residual_a"] < 1e-9
    assert r_wide["max_kcl_residual_a"] < 1e-9
    assert r_tight["overlap_length_mm"] == pytest.approx(60.0, abs=1e-6)
    assert r_tight["next_peak_v"] > r_wide["next_peak_v"] > 0.0
    assert r_tight["fext_peak_v"] > r_wide["fext_peak_v"] > 0.0
    assert r_tight["provenance"]["conservation"]["passed"] is True

    with pytest.raises(ValueError, match="No parallel coupled overlap"):
        solve_board_ibis_coupled_transient(b_tight, "AGG", "FAR", doc, model_name="CMOS_Z")
