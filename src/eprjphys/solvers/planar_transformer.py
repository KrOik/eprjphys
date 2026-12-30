"""Planar PCB transformer 1D Dowell AC loss, leakage inductance & CM capacitance solver.

Models arbitrary layer interleaving sequences (e.g. ``("P","S","P","S")`` vs
``("P","P","S","S")``) using:
- Exact 1D magneto-quasistatic symmetric/antisymmetric slab eddy-current
  dissipation ratio ``F_r(xi, H_L, H_R)`` (equivalent to Dowell 1966 / Ferreira
  for arbitrary layer MMF profiles),
- Exact DC magnetic-energy leakage inductance ``L_leak`` integrated across all
  copper layers and insulation gaps,
- Magnetizing inductance ``L_m`` and coupling factor ``k``,
- Inter-winding parallel-plate common-mode capacitance ``C_ps`` and displacement
  current ``i_cm = C_ps * dV/dt``.

``dowell_confidence`` is ``verified`` (exact 1D field integration); overall
results are tagged ``screen_only`` (omits 2D end-turn fringing and core loss).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1.0e-7
_EPS0 = 8.8541878128e-12
_RHO_CU_20C = 1.7241e-8
_ALPHA_CU_20C = 0.00393


@dataclass(frozen=True)
class PlanarTransformerSpec:
    """Stackup, interleaving sequence, core, and excitation for a planar transformer."""

    layer_sequence: tuple[str, ...] = ("P", "S", "P", "S")
    turns_per_layer_p: int = 2
    turns_per_layer_s: int = 2
    copper_thickness_mm: float = 0.070
    insulation_thickness_mm: float = 0.15
    winding_width_mm: float = 8.0
    mean_turn_length_mm: float = 45.0
    core_ae_mm2: float = 40.0
    core_le_mm: float = 35.0
    core_mu_e: float = 1200.0
    er_insulation: float = 4.2
    freq_khz: float = 250.0
    dv_dt_v_ns: float = 20.0
    ambient_c: float = 25.0


def dowell_layer_fr(xi: float, h_l: float, h_r: float) -> float:
    """Exact 1D conducting-slab AC/DC resistance ratio for boundary fields ``(h_l, h_r)``."""
    dh = h_r - h_l
    if abs(dh) < 1e-18:
        return 1.0
    if xi < 1e-3:
        # Taylor-safe DC limit avoiding 0/0 cancellation.
        h_s = 0.5 * (h_r + h_l)
        return 1.0 + (xi**4) * ((1.0 / 45.0) + (2.0 / 3.0) * ((h_s / dh) ** 2))
    h_s = 0.5 * (h_r + h_l)
    h_a = 0.5 * dh
    sh = math.sinh(xi)
    ch = math.cosh(xi)
    sn = math.sin(xi)
    cs = math.cos(xi)
    # Prevent cosh overflow at extreme frequencies.
    if xi > 40.0:
        term_even = 1.0
        term_odd = 1.0
    else:
        term_even = (sh - sn) / (ch + cs)
        term_odd = (sh + sn) / (ch - cs)
    return (2.0 * xi / (dh * dh)) * (h_s * h_s * term_even + h_a * h_a * term_odd)


def analyze_planar_transformer(spec: PlanarTransformerSpec) -> dict[str, Any]:
    """Compute Dowell AC/DC loss ratio, leakage inductance, coupling & CM capacitance."""
    seq = tuple(s.upper() for s in spec.layer_sequence)
    if len(seq) < 2 or any(s not in ("P", "S") for s in seq):
        raise ValueError("layer_sequence must contain at least 2 entries of 'P' or 'S'")
    n_p_layers = seq.count("P")
    n_s_layers = seq.count("S")
    if n_p_layers == 0 or n_s_layers == 0:
        raise ValueError("layer_sequence must include both 'P' and 'S' layers")
    if spec.turns_per_layer_p < 1 or spec.turns_per_layer_s < 1:
        raise ValueError("turns_per_layer_p and turns_per_layer_s must be >= 1")
    if (
        spec.copper_thickness_mm <= 0.0
        or spec.insulation_thickness_mm <= 0.0
        or spec.winding_width_mm <= 0.0
        or spec.mean_turn_length_mm <= 0.0
        or spec.freq_khz <= 0.0
    ):
        raise ValueError("Geometry and frequency parameters must be positive")
    if spec.core_ae_mm2 <= 0.0 or spec.core_le_mm <= 0.0 or spec.core_mu_e <= 0.0:
        raise ValueError("Core parameters must be positive")

    n_p = n_p_layers * spec.turns_per_layer_p
    n_s = n_s_layers * spec.turns_per_layer_s
    turns_ratio = n_p / n_s

    h_cu = spec.copper_thickness_mm * 1.0e-3
    h_ins = spec.insulation_thickness_mm * 1.0e-3
    b_w = spec.winding_width_mm * 1.0e-3
    l_mlt = spec.mean_turn_length_mm * 1.0e-3
    rho_cu = _RHO_CU_20C * (1.0 + _ALPHA_CU_20C * (spec.ambient_c - 20.0))
    f_hz = spec.freq_khz * 1.0e3
    delta_m = math.sqrt(rho_cu / (math.pi * f_hz * _MU0))
    xi = h_cu / delta_m

    # Walk layer stack accumulating normalized MMF (referred to unit primary current I_p = 1 A).
    f_mmf = 0.0
    leak_integral = 0.0  # sum of integral F(z)^2 dz
    p_dc_sum = 0.0
    p_ac_sum = 0.0
    layer_reports: list[dict[str, Any]] = []
    n_ps_interfaces = 0

    for idx, kind in enumerate(seq):
        f_l = f_mmf
        if kind == "P":
            df = float(spec.turns_per_layer_p)
            n_lay = spec.turns_per_layer_p
            r_dc_lay = rho_cu * (n_lay * l_mlt) / ((b_w / n_lay) * h_cu)
            i_lay_sq = 1.0
        else:
            # Amp-turn balance: I_s = I_p * (N_p / N_s)
            df = -turns_ratio * float(spec.turns_per_layer_s)
            n_lay = spec.turns_per_layer_s
            r_dc_lay = rho_cu * (n_lay * l_mlt) / ((b_w / n_lay) * h_cu)
            i_lay_sq = turns_ratio * turns_ratio
        f_r = f_l + df
        f_mmf = f_r

        fr_lay = dowell_layer_fr(xi, f_l, f_r)
        p_dc_lay = i_lay_sq * r_dc_lay
        p_ac_lay = p_dc_lay * fr_lay
        p_dc_sum += p_dc_lay
        p_ac_sum += p_ac_lay

        # Magnetic energy integral in copper slab: (h_cu / 3) * (F_L^2 + F_L*F_R + F_R^2).
        leak_integral += (h_cu / 3.0) * (f_l * f_l + f_l * f_r + f_r * f_r)
        if idx < len(seq) - 1:
            leak_integral += h_ins * (f_r * f_r)
            if seq[idx + 1] != kind:
                n_ps_interfaces += 1

        layer_reports.append(
            {
                "layer": idx + 1,
                "winding": kind,
                "mmf_left": f_l,
                "mmf_right": f_r,
                "fr_ac_dc": fr_lay,
            }
        )

    mmf_residual = abs(f_mmf)
    ac_to_dc_ratio = p_ac_sum / max(p_dc_sum, 1.0e-18)
    l_leak_h = (_MU0 * l_mlt / b_w) * leak_integral
    l_m_h = _MU0 * spec.core_mu_e * (n_p * n_p) * (spec.core_ae_mm2 * 1e-6) / (
        spec.core_le_mm * 1e-3
    )
    coupling_k = math.sqrt(max(0.0, 1.0 - l_leak_h / max(l_m_h, 1.0e-18)))

    c_ps_f = n_ps_interfaces * _EPS0 * spec.er_insulation * (b_w * l_mlt) / h_ins
    i_cm_peak_a = c_ps_f * (spec.dv_dt_v_ns * 1.0e9)

    mmf_ok = mmf_residual < 1.0e-9
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="1D_Dowell_Ferreira_EddyCurrent_LeakageEnergy_ParallelPlate_Cps",
        material_basis="iec60028_cu_and_user_core_mu",
        validity_bounds=(
            f"xi={xi:.3f}, mmf_residual={mmf_residual:.3e}, n_ps_if={n_ps_interfaces}",
            "Exact 1D layer eddy-current & leakage energy integrals",
        ),
        failure_conditions=(
            "Omits 2D end-winding fringing, gap-fringing losses, and core hysteresis loss",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(mmf_ok),
        "mmf_residual": mmf_residual,
        "dowell_confidence": "verified" if mmf_ok else "screen_only",
    }

    return {
        "layer_sequence": list(seq),
        "n_primary_turns": n_p,
        "n_secondary_turns": n_s,
        "turns_ratio": turns_ratio,
        "xi_h_over_delta": xi,
        "skin_depth_um": delta_m * 1.0e6,
        "r_dc_total_ref_p_mohm": p_dc_sum * 1.0e3,
        "r_ac_total_ref_p_mohm": p_ac_sum * 1.0e3,
        "ac_to_dc_ratio": ac_to_dc_ratio,
        "l_leak_uh": l_leak_h * 1.0e6,
        "l_mag_uh": l_m_h * 1.0e6,
        "coupling_k": coupling_k,
        "n_ps_interfaces": n_ps_interfaces,
        "c_ps_pf": c_ps_f * 1.0e12,
        "i_cm_peak_a": i_cm_peak_a,
        "mmf_residual": mmf_residual,
        "layers": layer_reports,
        "dowell_confidence": "verified" if mmf_ok else "screen_only",
        "confidence_level": "screen_only",
        "provenance": prov,
    }
