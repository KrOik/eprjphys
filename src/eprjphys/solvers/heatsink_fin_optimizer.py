"""Plate-fin heatsink thermal resistance & fin-count optimizer.

Models extruded/machined rectangular plate-fin heatsinks under either:
- Natural convection (vertical parallel-plate Bar-Cohen & Rohsenow 1984 / Elenbaas
  composite channel Nusselt correlation), or
- Forced convection (developing rectangular channel laminar/turbulent Nusselt blend).

Includes temperature-dependent 1 atm dry-air properties evaluated at the film
temperature, linearized cavity-weighted surface radiation, adiabatic-tip corrected
fin efficiency ``tanh(m * H_c) / (m * H_c)``, 1D base conduction, and optional
interface thermal resistance.

Results are tagged ``screen_only`` because uniform fin-base temperature and
idealized 2D parallel-plate airflow neglect spreading resistance, shroud bypass,
and board-level blockage effects.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_GRAVITY_M_S2 = 9.80665
_SIGMA_SB = 5.670374419e-8


@dataclass(frozen=True)
class PlateFinHeatsinkSpec:
    """Geometric, material, and operating parameters for a plate-fin heatsink."""

    base_length_mm: float = 50.0
    base_width_mm: float = 50.0
    base_thickness_mm: float = 4.0
    fin_height_mm: float = 25.0
    fin_thickness_mm: float = 1.5
    fin_count: int = 10
    k_material_w_mk: float = 205.0
    power_w: float = 15.0
    ambient_c: float = 25.0
    air_velocity_m_s: float = 0.0
    emissivity: float = 0.85
    contact_r_k_w: float = 0.0
    source_x_mm: float | None = None
    source_y_mm: float | None = None


def _air_properties(t_film_c: float) -> tuple[float, float, float, float, float]:
    """Return ``(k_w_mk, nu_m2_s, pr, alpha_m2_s, beta_1_k)`` for dry air at 1 atm."""
    t_k = max(200.0, t_film_c + 273.15)
    # Sutherland-like smooth correlations valid across roughly -20..250 C.
    k_air = 0.0241 * (t_k / 273.15) ** 0.81
    rho = 101325.0 / (287.058 * t_k)
    mu = 1.716e-5 * (t_k / 273.15) ** 1.5 * (273.15 + 110.4) / (t_k + 110.4)
    cp = 1005.0 + 0.08 * (t_film_c - 20.0)
    cp = max(990.0, min(1060.0, cp))
    nu = mu / rho
    alpha = k_air / (rho * cp)
    pr = nu / alpha
    beta = 1.0 / t_k
    return k_air, nu, pr, alpha, beta


def _validate_spec(spec: PlateFinHeatsinkSpec) -> float:
    if spec.base_length_mm <= 0.0 or spec.base_width_mm <= 0.0:
        raise ValueError("base_length_mm and base_width_mm must be positive")
    if spec.base_thickness_mm <= 0.0 or spec.fin_height_mm <= 0.0:
        raise ValueError("base_thickness_mm and fin_height_mm must be positive")
    if spec.fin_thickness_mm <= 0.0:
        raise ValueError("fin_thickness_mm must be positive")
    if spec.fin_count < 2:
        raise ValueError("fin_count must be at least 2")
    if spec.k_material_w_mk <= 0.0:
        raise ValueError("k_material_w_mk must be positive")
    if spec.power_w < 0.0:
        raise ValueError("power_w must be non-negative")
    if spec.air_velocity_m_s < 0.0:
        raise ValueError("air_velocity_m_s must be non-negative")
    if not (0.0 <= spec.emissivity <= 1.0):
        raise ValueError("emissivity must be in [0, 1]")
    if spec.contact_r_k_w < 0.0:
        raise ValueError("contact_r_k_w must be non-negative")
    spacing_mm = (spec.base_width_mm - spec.fin_count * spec.fin_thickness_mm) / (
        spec.fin_count - 1
    )
    if spacing_mm <= 0.0:
        raise ValueError("fins exceed base_width_mm; reduce fin_count or fin_thickness_mm")
    return spacing_mm


def _channel_h_conv(
    *,
    spacing_m: float,
    fin_height_m: float,
    length_m: float,
    air_velocity_m_s: float,
    dt_k: float,
    t_film_c: float,
) -> tuple[float, str, float, float]:
    k_air, nu, pr, alpha, beta = _air_properties(t_film_c)
    if air_velocity_m_s <= 0.0:
        dt_eff = max(dt_k, 1e-4)
        ra_s = (
            _GRAVITY_M_S2
            * beta
            * dt_eff
            * (spacing_m**3)
            / (nu * alpha)
            * (spacing_m / length_m)
        )
        ra_s = max(ra_s, 1e-9)
        nu_s = (576.0 / (ra_s * ra_s) + 2.873 / math.sqrt(ra_s)) ** (-0.5)
        h_conv = nu_s * k_air / spacing_m
        return h_conv, "natural_elenbaas", nu_s, ra_s

    d_h = 2.0 * spacing_m * fin_height_m / (spacing_m + fin_height_m)
    re_dh = air_velocity_m_s * d_h / nu
    gz = re_dh * pr * d_h / length_m
    nu_lam = math.sqrt(7.54 * 7.54 + (1.841 * (max(gz, 1e-9) ** (1.0 / 3.0))) ** 2)
    if re_dh <= 2300.0:
        nu_val = nu_lam
        regime = "forced_laminar"
    elif re_dh >= 4000.0:
        f_darcy = (0.790 * math.log(re_dh) - 1.64) ** (-2.0)
        nu_val = (
            (f_darcy / 8.0)
            * (re_dh - 1000.0)
            * pr
            / (1.0 + 12.7 * math.sqrt(f_darcy / 8.0) * (pr ** (2.0 / 3.0) - 1.0))
        )
        regime = "forced_turbulent"
    else:
        w = (re_dh - 2300.0) / 1700.0
        f_4k = (0.790 * math.log(4000.0) - 1.64) ** (-2.0)
        nu_4k = (
            (f_4k / 8.0)
            * (4000.0 - 1000.0)
            * pr
            / (1.0 + 12.7 * math.sqrt(f_4k / 8.0) * (pr ** (2.0 / 3.0) - 1.0))
        )
        nu_val = (1.0 - w) * nu_lam + w * nu_4k
        regime = "forced_transitional"
    h_conv = nu_val * k_air / d_h
    return h_conv, regime, nu_val, re_dh


def evaluate_plate_fin_heatsink(
    spec: PlateFinHeatsinkSpec, *, max_iters: int = 80, tol_k: float = 1e-9
) -> dict[str, Any]:
    """Compute self-consistent thermal resistance and temperatures for a plate-fin heatsink."""
    spacing_mm = _validate_spec(spec)
    length_m = spec.base_length_mm * 1e-3
    width_m = spec.base_width_mm * 1e-3
    t_b_m = spec.base_thickness_mm * 1e-3
    h_m = spec.fin_height_mm * 1e-3
    t_f_m = spec.fin_thickness_mm * 1e-3
    s_m = spacing_mm * 1e-3
    n_fins = spec.fin_count
    k_mat = spec.k_material_w_mk

    # Adiabatic-tip corrected fin height for standard thin-fin efficiency.
    h_c_m = h_m + 0.5 * t_f_m
    a_base_exposed = (n_fins - 1) * s_m * length_m
    a_fin_single = 2.0 * h_c_m * length_m
    a_fins_inner = (n_fins - 1) * a_fin_single
    a_outer_sides = 2.0 * h_c_m * length_m
    a_total_m2 = a_base_exposed + a_fins_inner + a_outer_sides

    # Open-top parallel-plate cavity view factor to ambient (Hottel crossed-string).
    f_cavity = math.sqrt(1.0 + (h_m / s_m) ** 2) - (h_m / s_m)
    a_rad_eff_m2 = a_outer_sides + f_cavity * (a_base_exposed + a_fins_inner)
    rad_area_ratio = a_rad_eff_m2 / a_total_m2

    r_base_k_w = t_b_m / (k_mat * width_m * length_m)
    t_amb_k = spec.ambient_c + 273.15

    # Fixed-point iteration for fin-root temperature rise dt_root above ambient.
    dt_root = 20.0 if spec.power_w > 0.0 else 0.0
    h_conv = 5.0
    h_rad = 0.0
    h_eff = 5.0
    eta_f = 1.0
    a_eff_m2 = a_total_m2
    regime = "natural_elenbaas"
    nusselt = 0.0
    dimless_number = 0.0
    converged = spec.power_w == 0.0
    iters = 0

    for step in range(1, max_iters + 1):
        iters = step
        t_film_c = spec.ambient_c + 0.5 * dt_root
        h_conv, regime, nusselt, dimless_number = _channel_h_conv(
            spacing_m=s_m,
            fin_height_m=h_m,
            length_m=length_m,
            air_velocity_m_s=spec.air_velocity_m_s,
            dt_k=dt_root,
            t_film_c=t_film_c,
        )
        t_surf_k = t_amb_k + max(dt_root, 0.0)
        h_rad_raw = (
            spec.emissivity
            * _SIGMA_SB
            * (t_surf_k + t_amb_k)
            * (t_surf_k * t_surf_k + t_amb_k * t_amb_k)
        )
        h_rad = h_rad_raw * rad_area_ratio
        h_eff = max(h_conv + h_rad, 1e-6)

        m = math.sqrt(2.0 * h_eff / (k_mat * t_f_m))
        mh = m * h_c_m
        eta_f = math.tanh(mh) / mh if mh > 1e-9 else 1.0
        a_eff_m2 = a_base_exposed + (a_fins_inner + a_outer_sides) * eta_f

        r_conv_rad = 1.0 / (h_eff * a_eff_m2)
        dt_new = spec.power_w * r_conv_rad
        if abs(dt_new - dt_root) <= tol_k:
            dt_root = dt_new
            converged = True
            break
        # Light damping guarantees stability in low-Ra natural convection.
        dt_root = 0.6 * dt_new + 0.4 * dt_root

    r_conv_rad_k_w = 1.0 / (h_eff * a_eff_m2)
    r_sa_k_w = r_base_k_w + r_conv_rad_k_w
    t_fin_root_c = spec.ambient_c + dt_root
    t_base_bottom_c = t_fin_root_c + spec.power_w * r_base_k_w

    r_spreading_avg_k_w = 0.0
    r_spreading_max_k_w = 0.0
    if spec.source_x_mm is not None and spec.source_y_mm is not None:
        from eprjphys.solvers.thermal_spreading_3d import (
            SpreadingPlateSpec,
            solve_thermal_spreading_3d,
        )

        h_sink_eff = 1.0 / max(r_conv_rad_k_w * width_m * length_m, 1e-18)
        sp = solve_thermal_spreading_3d(
            SpreadingPlateSpec(
                plate_x_mm=spec.base_length_mm,
                plate_y_mm=spec.base_width_mm,
                thickness_mm=spec.base_thickness_mm,
                source_x_mm=spec.source_x_mm,
                source_y_mm=spec.source_y_mm,
                k_xy_w_mk=k_mat,
                k_z_w_mk=k_mat,
                h_bottom_w_m2k=h_sink_eff,
                power_w=spec.power_w,
                ambient_c=spec.ambient_c,
                n_terms=60,
            )
        )
        r_spreading_avg_k_w = float(sp["r_spreading_avg_k_w"])
        r_spreading_max_k_w = float(sp["r_spreading_max_k_w"])

    r_total_k_w = r_sa_k_w + r_spreading_avg_k_w + spec.contact_r_k_w
    t_source_avg_c = t_base_bottom_c + spec.power_w * (r_spreading_avg_k_w + spec.contact_r_k_w)
    t_source_peak_c = t_base_bottom_c + spec.power_w * (r_spreading_max_k_w + spec.contact_r_k_w)
    t_source_c = t_source_avg_c

    q_conv_w = h_conv * a_eff_m2 * dt_root
    q_rad_w = h_rad * a_eff_m2 * dt_root
    q_total_w = q_conv_w + q_rad_w
    energy_err_w = abs(q_total_w - spec.power_w)
    energy_rel = energy_err_w / max(spec.power_w, 1e-12)

    prov = PhysicsProvenance(
        model_basis="empirical",
        governing_equation=(
            "BarCohen_Rohsenow_Elenbaas_Natural_or_Developing_Channel_Forced_Convection_"
            "plus_Cavity_Radiation_and_Adiabatic_Tip_Fin_Efficiency"
        ),
        material_basis="air_1atm_film_temp_and_user_solid_k",
        validity_bounds=(
            f"energy_balance_rel={energy_rel:.3e}, converged={converged}, iterations={iters}",
            "Uniform fin-root temperature; 1D adiabatic-tip fin conduction H_c = H + t_f/2",
        ),
        failure_conditions=(
            "3D base spreading resistance dominates for concentrated small heat sources",
            "Shroud bypass flow or board-level blockage reduces effective channel velocity",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_rel < 1e-7 and converged),
        "energy_balance_rel": energy_rel,
        "energy_error_w": energy_err_w,
        "iterations": iters,
    }

    return {
        "fin_count": n_fins,
        "fin_spacing_mm": spacing_mm,
        "regime": regime,
        "nusselt": nusselt,
        "dimless_number": dimless_number,
        "dimless_name": "Ra_S_star" if spec.air_velocity_m_s <= 0.0 else "Re_Dh",
        "h_conv_w_m2k": h_conv,
        "h_rad_eff_w_m2k": h_rad,
        "h_eff_w_m2k": h_eff,
        "fin_efficiency": eta_f,
        "radiation_view_factor": f_cavity,
        "total_area_cm2": a_total_m2 * 1e4,
        "effective_area_cm2": a_eff_m2 * 1e4,
        "r_base_k_w": r_base_k_w,
        "r_conv_rad_k_w": r_conv_rad_k_w,
        "r_spreading_avg_k_w": r_spreading_avg_k_w,
        "r_spreading_max_k_w": r_spreading_max_k_w,
        "r_sa_k_w": r_sa_k_w,
        "r_total_k_w": r_total_k_w,
        "t_fin_root_c": t_fin_root_c,
        "t_base_c": t_base_bottom_c,
        "t_source_c": t_source_c,
        "t_source_avg_c": t_source_avg_c,
        "t_source_peak_c": t_source_peak_c,
        "q_conv_w": q_conv_w,
        "q_rad_w": q_rad_w,
        "q_balance_rel": energy_rel,
        "converged": converged,
        "iterations": iters,
        "confidence_level": "screen_only",
        "provenance": prov,
    }


def optimize_fin_count(
    base_spec: PlateFinHeatsinkSpec,
    *,
    min_fins: int = 3,
    max_fins: int = 40,
    min_spacing_mm: float = 1.0,
) -> dict[str, Any]:
    """Sweep ``fin_count`` to find the minimum sink-to-ambient thermal resistance ``R_sa``."""
    if min_fins < 2 or max_fins < min_fins:
        raise ValueError("Require 2 <= min_fins <= max_fins")
    if min_spacing_mm <= 0.0:
        raise ValueError("min_spacing_mm must be positive")

    sweep: list[dict[str, Any]] = []
    for n_fins in range(min_fins, max_fins + 1):
        spacing_mm = (base_spec.base_width_mm - n_fins * base_spec.fin_thickness_mm) / (n_fins - 1)
        if spacing_mm < min_spacing_mm:
            break
        res = evaluate_plate_fin_heatsink(replace(base_spec, fin_count=n_fins))
        sweep.append(
            {
                "fin_count": n_fins,
                "fin_spacing_mm": spacing_mm,
                "r_sa_k_w": res["r_sa_k_w"],
                "r_total_k_w": res["r_total_k_w"],
                "t_base_c": res["t_base_c"],
                "h_conv_w_m2k": res["h_conv_w_m2k"],
                "fin_efficiency": res["fin_efficiency"],
                "q_rad_w": res["q_rad_w"],
            }
        )

    if not sweep:
        raise ValueError("No feasible fin_count satisfies min_spacing_mm")

    best_row = min(sweep, key=lambda r: r["r_sa_k_w"])
    optimal_eval = evaluate_plate_fin_heatsink(replace(base_spec, fin_count=best_row["fin_count"]))
    return {
        "optimal_fin_count": best_row["fin_count"],
        "optimal_spacing_mm": best_row["fin_spacing_mm"],
        "optimal_r_sa_k_w": best_row["r_sa_k_w"],
        "optimal_t_base_c": best_row["t_base_c"],
        "optimal": optimal_eval,
        "sweep": sweep,
        "min_spacing_mm": min_spacing_mm,
        "confidence_level": "screen_only",
        "provenance": optimal_eval["provenance"],
    }
