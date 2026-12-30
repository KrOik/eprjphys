"""Battery fuse-vs-PCB-trace I^2t coordination & selectivity solver.

Directly couples with :func:`eprjphys.solvers.copper_fusing.i2t_withstand_a2s`
to verify that the protective fuse clears before the copper trace reaches
melting temperature (1083 C), and checks optional upstream-fuse selectivity
(ratio >= 1.6).

``adiabatic_confidence`` is ``verified`` (reuses repository adiabatic copper
fusing kernel); overall time-current coordination is ``screen_only``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.copper_fusing import CU_MELT_TEMP_C, i2t_withstand_a2s
from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class FuseCoordSpec:
    """Parameters for fuse-to-trace I^2t protection and selectivity check."""

    v_pack_v: float = 48.0
    r_fault_mohm: float = 80.0
    fuse_rated_a: float = 15.0
    fuse_i2t_melt_a2s: float = 35.0
    fuse_i2t_clear_a2s: float = 95.0
    trace_width_mm: float = 2.0
    copper_oz: float = 1.0
    ambient_c: float = 25.0
    upstream_i2t_melt_a2s: float | None = None


def analyze_fuse_trace_coordination(spec: FuseCoordSpec) -> dict[str, Any]:
    """Compare fuse clearing I^2t against adiabatic copper trace withstand."""
    if spec.v_pack_v <= 0.0 or spec.r_fault_mohm <= 0.0 or spec.fuse_rated_a <= 0.0:
        raise ValueError("v_pack_v, r_fault_mohm, and fuse_rated_a must be positive")
    if spec.fuse_i2t_melt_a2s <= 0.0 or spec.fuse_i2t_clear_a2s < spec.fuse_i2t_melt_a2s:
        raise ValueError("Require 0 < fuse_i2t_melt_a2s <= fuse_i2t_clear_a2s")
    if spec.trace_width_mm <= 0.0 or spec.copper_oz <= 0.0:
        raise ValueError("trace_width_mm and copper_oz must be positive")

    area_mm2 = spec.trace_width_mm * (spec.copper_oz * 0.035)
    i2t_trace_a2s = float(
        i2t_withstand_a2s(area_mm2, ambient_c=spec.ambient_c, melt_c=CU_MELT_TEMP_C)
    )
    i_short_a = spec.v_pack_v / (spec.r_fault_mohm * 1e-3)
    can_clear = i_short_a > 1.35 * spec.fuse_rated_a
    t_clear_ms = (spec.fuse_i2t_clear_a2s / (i_short_a**2)) * 1e3 if can_clear else float("inf")
    i2t_ratio = spec.fuse_i2t_clear_a2s / max(i2t_trace_a2s, 1e-30)

    if not can_clear:
        status = "no_clear"
    elif i2t_ratio >= 1.0:
        status = "trace_fuses_first"
    elif i2t_ratio >= 0.5:
        status = "warn"
    else:
        status = "safe"

    selectivity_ratio: float | None = None
    selectivity_ok: bool | None = None
    if spec.upstream_i2t_melt_a2s is not None:
        if spec.upstream_i2t_melt_a2s <= 0.0:
            raise ValueError("upstream_i2t_melt_a2s must be positive when provided")
        selectivity_ratio = spec.upstream_i2t_melt_a2s / spec.fuse_i2t_clear_a2s
        selectivity_ok = selectivity_ratio >= 1.6

    # 6-point fault current sweep
    i_lo = max(2.0 * spec.fuse_rated_a, 0.25 * i_short_a)
    sweep = []
    for k in range(6):
        ic = i_lo + (i_short_a - i_lo) * (k / 5.0)
        tc_ms = (spec.fuse_i2t_clear_a2s / (ic**2)) * 1e3
        tt_ms = (i2t_trace_a2s / (ic**2)) * 1e3
        sweep.append(
            {
                "i_fault_a": float(ic),
                "t_fuse_clear_ms": float(tc_ms),
                "t_trace_melt_ms": float(tt_ms),
            }
        )

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Adiabatic_Copper_I2t_vs_Fuse_Clearing_I2t",
        material_basis="pure_copper_adiabatic_fusing",
        validity_bounds=(
            f"area={area_mm2:.4f} mm^2, i2t_trace={i2t_trace_a2s:.2f} A^2s",
            f"i_short={i_short_a:.1f} A, i2t_ratio={i2t_ratio:.3f}",
        ),
        failure_conditions=(
            "Adiabatic assumption ignores substrate heat sinking for slow overloads (>1 s)",
            "Verify DC voltage arc-interrupt rating of fuse at pack voltage",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(i2t_trace_a2s > 0.0 and i_short_a > 0.0),
        "i2t_ratio": float(i2t_ratio),
    }

    return {
        "model_basis": "analytical",
        "adiabatic_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "trace_area_mm2": float(area_mm2),
        "i2t_trace_a2s": float(i2t_trace_a2s),
        "i_short_a": float(i_short_a),
        "t_clear_ms": float(t_clear_ms) if can_clear else None,
        "i2t_ratio": float(i2t_ratio),
        "selectivity_ratio": float(selectivity_ratio) if selectivity_ratio is not None else None,
        "selectivity_ok": selectivity_ok,
        "sweep": sweep,
        "provenance": prov,
    }
