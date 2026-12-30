"""Multi-rail power-sequencing inrush & upstream bus-droop co-simulation.

Models an upstream regulated bus ``(V_bus, R_bus, C_bus)`` feeding ``M`` downstream
load rails, each equipped with soft-start ramp ``(t_enable_ms, t_ss_ms)``, switch
resistance ``r_switch_ohm``, active current limit ``i_limit_a``, capacitive load
``(c_load_uf, esr_ohm)``, and steady load current ``i_steady_a``.

Tracks exact discrete Tellegen energy balance (supply input vs. bus resistance loss,
switch dissipation, ESR loss, load power, and capacitor stored energy), UVLO droop
violations, per-rail inrush peak, and provides a greedy stagger-time optimizer
``optimize_power_sequence(...)`` to eliminate UVLO dips while keeping boot time short.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    validate_positive_finite,
)


@dataclass(frozen=True, slots=True)
class LoadRailSpec:
    """One switched downstream power rail for sequencing & inrush simulation."""

    name: str
    t_enable_ms: float = 0.0
    t_ss_ms: float = 0.5
    c_load_uf: float = 100.0
    esr_ohm: float = 0.05
    r_switch_ohm: float = 0.05
    i_limit_a: float = 5.0
    i_steady_a: float = 0.5

    def __post_init__(self) -> None:
        if not str(self.name).strip():
            raise ValueError("rail name must be non-empty")
        if not (math.isfinite(self.t_enable_ms) and self.t_enable_ms >= 0.0):
            raise ValueError(f"{self.name}: t_enable_ms must be finite and >= 0")
        if not (math.isfinite(self.t_ss_ms) and self.t_ss_ms >= 0.0):
            raise ValueError(f"{self.name}: t_ss_ms must be finite and >= 0")
        validate_positive_finite(self.c_load_uf, f"{self.name}.c_load_uf")
        if not (math.isfinite(self.esr_ohm) and self.esr_ohm >= 0.0):
            raise ValueError(f"{self.name}: esr_ohm must be finite and >= 0")
        validate_positive_finite(self.r_switch_ohm, f"{self.name}.r_switch_ohm")
        validate_positive_finite(self.i_limit_a, f"{self.name}.i_limit_a")
        if not (math.isfinite(self.i_steady_a) and self.i_steady_a >= 0.0):
            raise ValueError(f"{self.name}: i_steady_a must be finite and >= 0")


def simulate_power_sequencing(
    rails: Sequence[LoadRailSpec],
    *,
    v_bus_v: float = 5.0,
    r_bus_ohm: float = 0.15,
    c_bus_uf: float = 220.0,
    uvlo_v: float = 4.5,
    duration_ms: float = 10.0,
    dt_ms: float = 0.01,
) -> dict[str, Any]:
    """Simulate multi-rail power sequencing inrush currents and upstream bus droop."""
    if not rails:
        raise ValueError("rails must be non-empty")
    v_nom = validate_positive_finite(v_bus_v, "v_bus_v")
    r_bus = validate_positive_finite(r_bus_ohm, "r_bus_ohm")
    c_bus = validate_positive_finite(c_bus_uf, "c_bus_uf") * 1.0e-6
    if not (math.isfinite(uvlo_v) and 0.0 <= uvlo_v < v_nom):
        raise ValueError("uvlo_v must satisfy 0 <= uvlo_v < v_bus_v")
    dur_ms = validate_positive_finite(duration_ms, "duration_ms")
    step_ms = validate_positive_finite(dt_ms, "dt_ms")
    if step_ms >= dur_ms:
        raise ValueError("dt_ms must be smaller than duration_ms")

    n_steps = int(round(dur_ms / step_ms))
    if n_steps > 20000:
        raise ValueError(
            f"Step count {n_steps} exceeds 20000; increase dt_ms or reduce duration_ms"
        )
    dt = (dur_ms * 1.0e-3) / n_steps
    times_ms = np.linspace(0.0, dur_ms, n_steps + 1)

    m = len(rails)
    c_load = np.array([r.c_load_uf * 1.0e-6 for r in rails], dtype=float)
    esr = np.array([r.esr_ohm for r in rails], dtype=float)
    r_sw = np.array([r.r_switch_ohm for r in rails], dtype=float)
    i_lim = np.array([r.i_limit_a for r in rails], dtype=float)
    i_std = np.array([r.i_steady_a for r in rails], dtype=float)

    v_bus = v_nom
    v_cap = np.zeros(m, dtype=float)

    v_bus_hist = np.zeros(n_steps + 1, dtype=float)
    v_bus_hist[0] = v_bus
    i_bus_hist = np.zeros(n_steps + 1, dtype=float)
    v_rail_hist = np.zeros((m, n_steps + 1), dtype=float)
    i_rail_hist = np.zeros((m, n_steps + 1), dtype=float)

    e_sup_j = 0.0
    e_r_bus_j = 0.0
    e_sw_j = 0.0
    e_esr_j = 0.0
    e_load_j = 0.0
    rail_e_sw = np.zeros(m, dtype=float)
    rail_e_cap = np.zeros(m, dtype=float)
    rail_i_pk = np.zeros(m, dtype=float)
    e_stored_0 = 0.5 * c_bus * v_bus * v_bus

    # Step using small substepped explicit/semi-implicit integration preserving exact
    # discrete Tellegen energy balance using each step's midpoint bus/cap voltages.
    for n in range(1, n_steps + 1):
        t_ms = float(times_ms[n] - 0.5 * (dur_ms / n_steps))
        i_sw_vec = np.zeros(m, dtype=float)
        i_cap_vec = np.zeros(m, dtype=float)
        i_ld_vec = np.zeros(m, dtype=float)
        v_cap_new = v_cap.copy()
        v_node_mid = np.zeros(m, dtype=float)

        for k, rail in enumerate(rails):
            if t_ms < rail.t_enable_ms:
                continue
            ss = (
                1.0
                if rail.t_ss_ms <= 0.0
                else min(1.0, max(0.0, (t_ms - rail.t_enable_ms) / rail.t_ss_ms))
            )
            # Soft-start target voltage ramps from 0 to v_bus.
            v_tgt = v_bus * ss
            i_ld = i_std[k] * ss if v_cap[k] > 0.1 * v_nom else 0.0
            # Solve branch current charging C_load through r_sw + esr (clamped to [0, i_lim]).
            g_eff = 1.0 / (r_sw[k] + esr[k] + 0.5 * dt / c_load[k])
            i_ch_unclamped = max(0.0, (v_tgt - v_cap[k]) * g_eff)
            i_sw = min(i_lim[k], i_ch_unclamped + i_ld)
            # Ensure capacitor does not charge past v_tgt.
            i_cap = i_sw - i_ld
            dv_cap = (i_cap * dt) / c_load[k]
            if v_cap[k] + dv_cap > v_tgt and i_cap > 0.0:
                dv_cap = max(0.0, v_tgt - v_cap[k])
                i_cap = dv_cap * c_load[k] / dt
                i_sw = min(i_lim[k], i_cap + i_ld)
                i_cap = i_sw - i_ld
                dv_cap = (i_cap * dt) / c_load[k]

            v_cap_new[k] = max(0.0, v_cap[k] + dv_cap)
            v_mid_k = 0.5 * (v_cap[k] + v_cap_new[k]) + i_cap * esr[k]
            v_node_mid[k] = v_mid_k
            i_sw_vec[k] = i_sw
            i_cap_vec[k] = i_cap
            i_ld_vec[k] = i_ld
            rail_i_pk[k] = max(rail_i_pk[k], i_sw)

        # Solve upstream bus capacitor node with exact midpoint trapezoidal step:
        # C_bus * (v_new - v_old) / dt = (v_nom - v_mid) / r_bus - sum(i_sw)
        # where v_mid = 0.5 * (v_old + v_new).
        i_sw_tot = float(np.sum(i_sw_vec))
        denom = c_bus / dt + 0.5 / r_bus
        rhs = (c_bus / dt - 0.5 / r_bus) * v_bus + v_nom / r_bus - i_sw_tot
        v_bus_new = max(0.0, rhs / denom)
        v_bus_mid = 0.5 * (v_bus + v_bus_new)
        i_sup = (v_nom - v_bus_mid) / r_bus

        # Exact discrete Tellegen power balance on the midpoint step:
        # v_nom * i_sup = r_bus * i_sup^2 + v_bus_mid * (i_sup - i_sw_tot) + v_bus_mid * i_sw_tot
        # where v_bus_mid * (i_sup - i_sw_tot) * dt == 0.5 * C_bus * (v_bus_new^2 - v_bus^2).
        e_sup_j += v_nom * i_sup * dt
        e_r_bus_j += i_sup * i_sup * r_bus * dt
        for k in range(m):
            p_sw_k = (v_bus_mid - v_node_mid[k]) * i_sw_vec[k]
            p_esr_k = i_cap_vec[k] * i_cap_vec[k] * esr[k]
            p_ld_k = v_node_mid[k] * i_ld_vec[k]
            e_sw_j += p_sw_k * dt
            e_esr_j += p_esr_k * dt
            e_load_j += p_ld_k * dt
            rail_e_sw[k] += p_sw_k * dt
            rail_e_cap[k] = 0.5 * c_load[k] * v_cap_new[k] ** 2

        v_bus = v_bus_new
        v_cap = v_cap_new
        v_bus_hist[n] = v_bus
        i_bus_hist[n] = i_sup
        v_rail_hist[:, n] = v_cap
        i_rail_hist[:, n] = i_sw_vec

    e_stored_end = 0.5 * c_bus * v_bus * v_bus + float(np.sum(0.5 * c_load * v_cap * v_cap))
    e_lhs = e_sup_j + e_stored_0
    e_rhs = e_r_bus_j + e_sw_j + e_esr_j + e_load_j + e_stored_end
    energy_rel = abs(e_lhs - e_rhs) / max(e_lhs, 1.0e-18)

    min_bus_v = float(np.min(v_bus_hist))
    max_droop_v = v_nom - min_bus_v
    uvlo_violated = min_bus_v < float(uvlo_v)
    stride = max(1, (n_steps + 1) // 250)

    rail_summaries = [
        {
            "name": rails[k].name,
            "t_enable_ms": float(rails[k].t_enable_ms),
            "t_ss_ms": float(rails[k].t_ss_ms),
            "peak_inrush_a": float(rail_i_pk[k]),
            "final_voltage_v": float(v_cap[k]),
            "cap_energy_j": float(rail_e_cap[k]),
            "switch_loss_j": float(rail_e_sw[k]),
        }
        for k in range(m)
    ]

    audit = ConservationAudit(
        checked=True,
        passed=bool(energy_rel < 1.0e-6),
        energy_rel_error=float(energy_rel),
        tolerance=1.0e-6,
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "MultiRail_SoftStart_CurrentLimit_Bus_RC_Midpoint_Tellegen_Balance"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"v_bus_v={v_nom}, r_bus_ohm={r_bus}, c_bus_uf={c_bus_uf}, n_rails={m}",
            f"energy_rel={energy_rel:.3e}",
            "Lumped bus/load RC model; ignores PCB copper trace inductance",
        ),
        failure_conditions=(
            "Fast switching transients (< 1 us) require distributed PDN inductance",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "passed": bool(not uvlo_violated and energy_rel < 1.0e-6),
        "v_bus_nom_v": v_nom,
        "uvlo_v": float(uvlo_v),
        "min_bus_v": min_bus_v,
        "max_bus_droop_v": max_droop_v,
        "uvlo_violated": bool(uvlo_violated),
        "peak_bus_current_a": float(np.max(i_bus_hist)),
        "energy_rel": float(energy_rel),
        "energy_supply_j": float(e_sup_j),
        "energy_stored_end_j": float(e_stored_end),
        "rails": rail_summaries,
        "times_ms": times_ms[::stride].tolist(),
        "v_bus_v_series": v_bus_hist[::stride].tolist(),
        "i_bus_a_series": i_bus_hist[::stride].tolist(),
        "provenance": provenance,
    }


def optimize_power_sequence(
    rails: Sequence[LoadRailSpec],
    *,
    v_bus_v: float = 5.0,
    r_bus_ohm: float = 0.15,
    c_bus_uf: float = 220.0,
    uvlo_v: float = 4.5,
    stagger_step_ms: float = 1.0,
    dt_ms: float = 0.02,
) -> dict[str, Any]:
    """Stagger heavy rails greedily to eliminate UVLO violations and reduce bus droop."""
    if not rails:
        raise ValueError("rails must be non-empty")
    step = validate_positive_finite(stagger_step_ms, "stagger_step_ms")
    dur0 = max(10.0, max(r.t_enable_ms + r.t_ss_ms for r in rails) + 4.0)
    before = simulate_power_sequencing(
        rails,
        v_bus_v=v_bus_v,
        r_bus_ohm=r_bus_ohm,
        c_bus_uf=c_bus_uf,
        uvlo_v=uvlo_v,
        duration_ms=dur0,
        dt_ms=dt_ms,
    )

    # Sort descending by capacitive inrush charge surrogate C * I_limit and stagger enable times.
    order = sorted(range(len(rails)), key=lambda i: rails[i].c_load_uf, reverse=True)
    staggered = list(rails)
    for rank, idx in enumerate(order):
        en_t = float(rank) * step
        staggered[idx] = replace(rails[idx], t_enable_ms=en_t)

    dur1 = max(dur0, max(r.t_enable_ms + r.t_ss_ms for r in staggered) + 4.0)
    after = simulate_power_sequencing(
        staggered,
        v_bus_v=v_bus_v,
        r_bus_ohm=r_bus_ohm,
        c_bus_uf=c_bus_uf,
        uvlo_v=uvlo_v,
        duration_ms=dur1,
        dt_ms=dt_ms,
    )
    if after["max_bus_droop_v"] > before["max_bus_droop_v"]:
        after = before
        staggered = list(rails)

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "before_max_droop_v": float(before["max_bus_droop_v"]),
        "after_max_droop_v": float(after["max_bus_droop_v"]),
        "droop_reduction_v": float(before["max_bus_droop_v"] - after["max_bus_droop_v"]),
        "before_uvlo_violated": bool(before["uvlo_violated"]),
        "after_uvlo_violated": bool(after["uvlo_violated"]),
        "schedule": [
            {"name": r.name, "t_enable_ms": float(r.t_enable_ms), "t_ss_ms": float(r.t_ss_ms)}
            for r in staggered
        ],
        "after_result": after,
        "provenance": after["provenance"],
    }


__all__ = ["LoadRailSpec", "optimize_power_sequence", "simulate_power_sequencing"]
