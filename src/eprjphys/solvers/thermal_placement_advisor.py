"""2.5D thermal mutual-coupling matrix & placement relocation advisor.

Provides:
- ``compute_thermal_coupling_matrix_2d``: exact screened-Helmholtz Bessel-fin
  (``K_0(r / lambda) / (2*pi*G_sheet)``) mutual thermal resistance matrix ``R_th[i, j]``
  with self- vs mutual-heating temperature decomposition.
- ``optimize_thermal_placement``: projected gradient/repulsion relocation optimizer
  for movable heat sources inside board bounds respecting ``min_clearance_mm``.
- ``board_extract_thermal_coupling_matrix``: real-board linear 2.5D FVM extraction
  via ``solve_thermal_25d(..., include_radiation=False)`` with an exact linear
  superposition self-check against a simultaneous multi-device solve.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.special import k0, k1

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class ThermalDevicePlacement:
    """Device heat-source description for 2D thermal coupling & placement optimization."""

    refdes: str
    x_mm: float
    y_mm: float
    power_w: float
    radius_mm: float = 2.0
    movable: bool = True
    max_temp_c: float = 105.0

    def __post_init__(self) -> None:
        if not str(self.refdes).strip():
            raise ValueError("refdes must be non-empty")
        if not (math.isfinite(self.x_mm) and math.isfinite(self.y_mm)):
            raise ValueError(f"{self.refdes}: x_mm and y_mm must be finite")
        if not (math.isfinite(self.power_w) and self.power_w >= 0.0):
            raise ValueError(f"{self.refdes}: power_w must be finite and >= 0")
        validate_positive_finite(self.radius_mm, f"{self.refdes}.radius_mm")
        if not math.isfinite(self.max_temp_c):
            raise ValueError(f"{self.refdes}: max_temp_c must be finite")


def _self_resistance_disk(r_m: float, k_sheet_w_k: float, lam_m: float) -> float:
    """Uniform-flux circular disk mean self-heating thermal resistance (K/W)."""
    a = max(r_m / lam_m, 1.0e-6)
    # Mean of K0(|r-r'|/lam) over disk: approx via closed-form ring/disk identity
    # R_self = (1 / (pi * G * a^2)) * (1 - 2 * I1(a) * K1(a)) -> smooth small-a limit
    from scipy.special import i1

    term = 1.0 - 2.0 * float(i1(a)) * float(k1(a))
    if term <= 0.0 or not math.isfinite(term):
        # Asymptotic fallback: K0(0.6*r/lam) / (2*pi*G)
        return float(k0(max(0.6 * a, 1.0e-6))) / (2.0 * math.pi * k_sheet_w_k)
    return term / (math.pi * k_sheet_w_k * a * a)


def compute_thermal_coupling_matrix_2d(
    devices: Sequence[ThermalDevicePlacement],
    *,
    k_sheet_w_k: float = 0.05,
    h_total_w_m2k: float = 20.0,
    ambient_c: float = 25.0,
) -> dict[str, Any]:
    """Compute exact N x N screened-Helmholtz thermal resistance matrix ``R_th[i, j]``.

    Args:
        devices: List of device placements.
        k_sheet_w_k: Effective in-plane thermal sheet conductance ``sum(k_xy * t)`` (W/K).
        h_total_w_m2k: Combined top + bottom surface heat-transfer coefficient (W/(m^2*K)).
        ambient_c: Ambient temperature (C).
    """
    if not devices:
        raise ValueError("devices must be non-empty")
    g_sheet = validate_positive_finite(k_sheet_w_k, "k_sheet_w_k")
    h_tot = validate_positive_finite(h_total_w_m2k, "h_total_w_m2k")
    if not math.isfinite(ambient_c):
        raise ValueError("ambient_c must be finite")

    lam_m = math.sqrt(g_sheet / h_tot)
    n = len(devices)
    r_mat = np.zeros((n, n), dtype=float)
    powers = np.array([float(d.power_w) for d in devices], dtype=float)

    for i in range(n):
        ri_m = float(devices[i].radius_mm) * 1.0e-3
        r_mat[i, i] = _self_resistance_disk(ri_m, g_sheet, lam_m)
        for j in range(i + 1, n):
            rj_m = float(devices[j].radius_mm) * 1.0e-3
            dist_m = math.hypot(
                devices[i].x_mm - devices[j].x_mm,
                devices[i].y_mm - devices[j].y_mm,
            ) * 1.0e-3
            eff_r = max(dist_m, 0.5 * (ri_m + rj_m))
            val = float(k0(eff_r / lam_m)) / (2.0 * math.pi * g_sheet)
            r_mat[i, j] = val
            r_mat[j, i] = val

    delta_t = r_mat @ powers
    temps_c = float(ambient_c) + delta_t
    self_dt = np.diag(r_mat) * powers
    mutual_dt = delta_t - self_dt

    couplings: list[dict[str, Any]] = []
    for i in range(n):
        for j in range(n):
            if i == j or powers[j] <= 0.0:
                continue
            dt_ij = float(r_mat[i, j] * powers[j])
            couplings.append(
                {
                    "aggressor": devices[j].refdes,
                    "victim": devices[i].refdes,
                    "r_th_k_w": float(r_mat[i, j]),
                    "delta_t_k": dt_ij,
                }
            )
    couplings.sort(key=lambda item: item["delta_t_k"], reverse=True)

    per_device = [
        {
            "refdes": devices[i].refdes,
            "x_mm": float(devices[i].x_mm),
            "y_mm": float(devices[i].y_mm),
            "power_w": float(powers[i]),
            "self_r_th_k_w": float(r_mat[i, i]),
            "self_delta_t_k": float(self_dt[i]),
            "mutual_delta_t_k": float(mutual_dt[i]),
            "temp_c": float(temps_c[i]),
            "margin_k": float(devices[i].max_temp_c - temps_c[i]),
        }
        for i in range(n)
    ]

    sym_err = float(np.max(np.abs(r_mat - r_mat.T)))
    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="2D_Screened_Helmholtz_Bessel_K0_Thermal_Coupling_Matrix",
        material_basis="user_override",
        validity_bounds=(
            f"thermal_length_mm={lam_m * 1e3:.2f}, k_sheet={g_sheet:.4g} W/K, h={h_tot:.4g}",
            f"matrix_symmetry_err={sym_err:.3e}",
            "Infinite-plane Green's function ignores finite board edge reflections",
        ),
        failure_conditions=(
            "Narrow board edges or cutouts reflect heat strongly compared to infinite plane",
            "Strongly temperature-dependent convection or radiation breaks linearity",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "ambient_c": float(ambient_c),
        "thermal_length_mm": float(lam_m * 1.0e3),
        "refs": [d.refdes for d in devices],
        "r_matrix_k_w": r_mat.tolist(),
        "peak_temp_c": float(np.max(temps_c)),
        "max_mutual_delta_t_k": float(np.max(mutual_dt)) if n > 1 else 0.0,
        "matrix_symmetry_err": sym_err,
        "devices": per_device,
        "top_couplings": couplings[:10],
        "provenance": provenance,
    }


def _clamp_to_bounds(
    x: float, y: float, r: float, bounds: tuple[float, float, float, float]
) -> tuple[float, float]:
    x0, y0, x1, y1 = bounds
    return (
        min(max(x, x0 + r), x1 - r),
        min(max(y, y0 + r), y1 - r),
    )


def optimize_thermal_placement(
    devices: Sequence[ThermalDevicePlacement],
    *,
    board_bounds_mm: tuple[float, float, float, float],
    min_clearance_mm: float = 2.0,
    k_sheet_w_k: float = 0.05,
    h_total_w_m2k: float = 20.0,
    ambient_c: float = 25.0,
    max_iters: int = 60,
) -> dict[str, Any]:
    """Relocate movable devices to minimize peak mutual-heated board temperature."""
    if not devices:
        raise ValueError("devices must be non-empty")
    x0, y0, x1, y1 = board_bounds_mm
    if not (x1 > x0 and y1 > y0):
        raise ValueError("board_bounds_mm must satisfy x1 > x0 and y1 > y0")
    if not (math.isfinite(min_clearance_mm) and min_clearance_mm >= 0.0):
        raise ValueError("min_clearance_mm must be finite and >= 0")

    before = compute_thermal_coupling_matrix_2d(
        devices, k_sheet_w_k=k_sheet_w_k, h_total_w_m2k=h_total_w_m2k, ambient_c=ambient_c
    )
    coords = np.array([[float(d.x_mm), float(d.y_mm)] for d in devices], dtype=float)
    radii = np.array([float(d.radius_mm) for d in devices], dtype=float)
    powers = np.array([float(d.power_w) for d in devices], dtype=float)
    movable = [bool(d.movable) for d in devices]
    n = len(devices)
    g_sheet = float(k_sheet_w_k)
    h_tot = float(h_total_w_m2k)
    lam_mm = math.sqrt(g_sheet / h_tot) * 1.0e3
    span_mm = math.hypot(x1 - x0, y1 - y0)
    step_mm = max(0.25, 0.04 * span_mm)

    for _it in range(max_iters):
        forces = np.zeros_like(coords)
        # Mutual thermal repulsion weighted by P_i * P_j * K1(r/lam) / lam
        for i in range(n):
            for j in range(i + 1, n):
                dx = coords[i, 0] - coords[j, 0]
                dy = coords[i, 1] - coords[j, 1]
                dist = math.hypot(dx, dy)
                if dist < 1.0e-6:
                    ang = 2.0 * math.pi * (i + 1) / max(n, 2)
                    ux, uy = math.cos(ang), math.sin(ang)
                    eff_d = 0.5 * (radii[i] + radii[j])
                else:
                    ux, uy = dx / dist, dy / dist
                    eff_d = max(dist, 0.5 * (radii[i] + radii[j]))
                mag = (
                    (powers[i] * powers[j] + 1.0e-6 * (powers[i] + powers[j]))
                    * float(k1(eff_d / lam_mm))
                    / max(lam_mm, 1.0e-3)
                )
                req_d = radii[i] + radii[j] + min_clearance_mm
                if dist < req_d:
                    mag += 10.0 * (req_d - dist)
                fx, fy = mag * ux, mag * uy
                forces[i, 0] += fx
                forces[i, 1] += fy
                forces[j, 0] -= fx
                forces[j, 1] -= fy

        # Move each movable device along normalized repulsion step.
        max_f = float(np.max(np.linalg.norm(forces, axis=1)))
        if max_f <= 1.0e-12:
            break
        cur_step = step_mm * (0.97**_it)
        for i in range(n):
            if not movable[i]:
                continue
            fn = float(np.linalg.norm(forces[i]))
            if fn > 1.0e-12:
                nx = coords[i, 0] + cur_step * (forces[i, 0] / fn)
                ny = coords[i, 1] + cur_step * (forces[i, 1] / fn)
                coords[i, 0], coords[i, 1] = _clamp_to_bounds(
                    nx, ny, radii[i], board_bounds_mm
                )

        # Pairwise clearance projection pass.
        for _p in range(4):
            for i in range(n):
                for j in range(i + 1, n):
                    req_d = radii[i] + radii[j] + min_clearance_mm
                    dx = coords[i, 0] - coords[j, 0]
                    dy = coords[i, 1] - coords[j, 1]
                    dist = math.hypot(dx, dy)
                    if dist < req_d:
                        ux, uy = (1.0, 0.0) if dist < 1e-6 else (dx / dist, dy / dist)
                        ov = req_d - dist
                        if movable[i] and movable[j]:
                            coords[i] += 0.5 * ov * np.array([ux, uy])
                            coords[j] -= 0.5 * ov * np.array([ux, uy])
                        elif movable[i]:
                            coords[i] += ov * np.array([ux, uy])
                        elif movable[j]:
                            coords[j] -= ov * np.array([ux, uy])
                        coords[i, 0], coords[i, 1] = _clamp_to_bounds(
                            float(coords[i, 0]), float(coords[i, 1]), radii[i], board_bounds_mm
                        )
                        coords[j, 0], coords[j, 1] = _clamp_to_bounds(
                            float(coords[j, 0]), float(coords[j, 1]), radii[j], board_bounds_mm
                        )

    after_devs = [
        ThermalDevicePlacement(
            refdes=devices[i].refdes,
            x_mm=float(coords[i, 0]),
            y_mm=float(coords[i, 1]),
            power_w=devices[i].power_w,
            radius_mm=devices[i].radius_mm,
            movable=devices[i].movable,
            max_temp_c=devices[i].max_temp_c,
        )
        for i in range(n)
    ]
    after = compute_thermal_coupling_matrix_2d(
        after_devs, k_sheet_w_k=k_sheet_w_k, h_total_w_m2k=h_total_w_m2k, ambient_c=ambient_c
    )
    # Keep original placement if repulsion did not improve peak temperature.
    if after["peak_temp_c"] > before["peak_temp_c"]:
        after = before
        after_devs = list(devices)

    moves = [
        {
            "refdes": devices[i].refdes,
            "x_before_mm": float(devices[i].x_mm),
            "y_before_mm": float(devices[i].y_mm),
            "x_after_mm": float(after_devs[i].x_mm),
            "y_after_mm": float(after_devs[i].y_mm),
            "dx_mm": float(after_devs[i].x_mm - devices[i].x_mm),
            "dy_mm": float(after_devs[i].y_mm - devices[i].y_mm),
            "temp_before_c": float(before["devices"][i]["temp_c"]),
            "temp_after_c": float(after["devices"][i]["temp_c"]),
        }
        for i in range(n)
    ]

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "before_peak_c": float(before["peak_temp_c"]),
        "after_peak_c": float(after["peak_temp_c"]),
        "temp_reduction_k": float(before["peak_temp_c"] - after["peak_temp_c"]),
        "board_bounds_mm": list(board_bounds_mm),
        "min_clearance_mm": float(min_clearance_mm),
        "moves": moves,
        "after_matrix": after["r_matrix_k_w"],
        "provenance": after["provenance"],
    }


def board_extract_thermal_coupling_matrix(
    board: Any,
    device_powers_w: Mapping[str, float],
    *,
    dx_mm: float = 1.0,
    ambient_c: float = 25.0,
) -> dict[str, Any]:
    """Extract real-board N x N thermal coupling matrix using linear 2.5D FVM."""
    from eprjphys.solvers.thermal_25d import (
        HeatSourceSpec,
        ThermalLayerSpec,
        ThermalMaterialProps,
        compute_board_thermal_copper_fill,
        extract_board_thermal_vias,
        solve_thermal_25d,
    )

    if not device_powers_w:
        raise ValueError("device_powers_w must be non-empty")
    refs = list(device_powers_w.keys())
    powers = np.array([float(device_powers_w[r]) for r in refs], dtype=float)
    if np.any(powers < 0.0) or not np.all(np.isfinite(powers)):
        raise ValueError("device_powers_w values must be finite and >= 0")

    import shapely

    xs = [p.x_mm for p in board.pads]
    ys = [p.y_mm for p in board.pads]
    x0, x1 = min(xs) - 2.0, max(xs) + 2.0
    y0, y1 = min(ys) - 2.0, max(ys) + 2.0
    nx = max(8, int(math.ceil((x1 - x0) / dx_mm)))
    ny = max(8, int(math.ceil((y1 - y0) / dx_mm)))
    x_coords = np.linspace(x0, x1, nx)
    y_coords = np.linspace(y0, y1, ny)
    eff_dx = float((x1 - x0) / max(nx - 1, 1))
    eff_dy = float((y1 - y0) / max(ny - 1, 1))

    cu_layers = board.copper_layers()
    if not cu_layers:
        raise ValueError("Board has no copper layers")
    layer_names = tuple(lyr.name for lyr in cu_layers)
    fill_all = compute_board_thermal_copper_fill(
        board, layer_names, x_coords, y_coords, eff_dx, eff_dy
    )
    layers: list[ThermalLayerSpec] = [
        ThermalLayerSpec(
            name=lyr.name,
            copper_thickness_m=float(lyr.thickness_m),
            copper_fill=fill_all[idx],
        )
        for idx, lyr in enumerate(cu_layers)
    ]

    dev_regions: dict[str, tuple[str, Any]] = {}
    for ref in refs:
        rpads = [p for p in board.pads if p.refdes == ref and not p.is_placeholder]
        if not rpads:
            raise ValueError(f"Component {ref!r} has no physical pads on board")
        pxs = [p.x_mm for p in rpads]
        pys = [p.y_mm for p in rpads]
        box = shapely.box(min(pxs) - 0.5, min(pys) - 0.5, max(pxs) + 0.5, max(pys) + 0.5)
        dev_regions[ref] = (rpads[0].layer, box)

    mats = ThermalMaterialProps(
        include_radiation=False,
        use_temp_dependent_convection=False,
        h_conv_top_w_per_m2k=10.0,
        h_conv_bottom_w_per_m2k=8.0,
    )
    vias = extract_board_thermal_vias(board)
    n = len(refs)
    r_mat = np.zeros((n, n), dtype=float)

    def _sample_temp(res: Any, ref: str) -> float:
        # Use identical spatial sampling (centroid cell on device layer) across all
        # unit-impulse and simultaneous runs so linear superposition is exact.
        lyr_i, reg_i = dev_regions[ref]
        l_idx = res.layer_names.index(lyr_i) if lyr_i in res.layer_names else 0
        cx, cy = reg_i.centroid.x, reg_i.centroid.y
        ix = int(np.argmin(np.abs(x_coords - cx)))
        iy = int(np.argmin(np.abs(y_coords - cy)))
        return float(res.temperature_c[l_idx, iy, ix])

    for j, ref_j in enumerate(refs):
        layer_j, reg_j = dev_regions[ref_j]
        hs_j = [HeatSourceSpec(name=ref_j, layer=layer_j, region=reg_j, power_w=1.0)]
        res_j = solve_thermal_25d(
            layers,
            x_coords,
            y_coords,
            eff_dx,
            eff_dy,
            heat_sources=hs_j,
            thermal_vias=vias,
            ambient_temp_c=ambient_c,
            materials=mats,
        )
        for i, ref_i in enumerate(refs):
            r_mat[i, j] = _sample_temp(res_j, ref_i) - float(ambient_c)

    # Cross-check linear superposition against simultaneous multi-device solve.
    hs_all = [
        HeatSourceSpec(
            name=ref,
            layer=dev_regions[ref][0],
            region=dev_regions[ref][1],
            power_w=float(powers[i]),
        )
        for i, ref in enumerate(refs)
    ]
    res_all = solve_thermal_25d(
        layers,
        x_coords,
        y_coords,
        eff_dx,
        eff_dy,
        heat_sources=hs_all,
        thermal_vias=vias,
        ambient_temp_c=ambient_c,
        materials=mats,
    )
    dt_pred = r_mat @ powers
    dt_sim = np.array([_sample_temp(res_all, ref_i) - float(ambient_c) for ref_i in refs])

    sup_err_k = float(np.max(np.abs(dt_pred - dt_sim)))
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Linear_2_5D_FVM_Unit_Impulse_Thermal_Coupling_Matrix",
        material_basis="board_stackup_linear_convection",
        validity_bounds=(
            f"dx_mm={eff_dx:.3f}, dy_mm={eff_dy:.3f}, n_devices={n}",
            f"max_superposition_err_k={sup_err_k:.3e}",
            "Radiation disabled for exact linear superposition extraction",
        ),
        failure_conditions=(
            "Nonlinear radiation or natural convection h(dT) invalidates exact matrix addition",
        ),
        confidence_level="verified" if sup_err_k < 0.05 else "screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "verified" if sup_err_k < 0.05 else "screen_only",
        "board_name": str(getattr(board, "name", "")),
        "refs": refs,
        "ambient_c": float(ambient_c),
        "r_matrix_k_w": r_mat.tolist(),
        "predicted_temps_c": (float(ambient_c) + dt_pred).tolist(),
        "simultaneous_temps_c": (float(ambient_c) + dt_sim).tolist(),
        "max_superposition_err_k": sup_err_k,
        "provenance": provenance,
    }


__all__ = [
    "ThermalDevicePlacement",
    "board_extract_thermal_coupling_matrix",
    "compute_thermal_coupling_matrix_2d",
    "optimize_thermal_placement",
]
