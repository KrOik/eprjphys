"""Analytical 2D rectangular power/ground cavity EM resonance and decap-damping solver.

Implements the exact Neumann-boundary TM_mn0 modal Green's function for a parallel-plate
PCB power/ground cavity with dielectric loss (tan delta), copper skin-depth conductor
loss (delta_s / d), and finite port-pad spatial sinc averaging.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

C0_M_S = 299792458.0
MU0_H_M = 4.0e-7 * math.pi
EPS0_F_M = 1.0 / (MU0_H_M * C0_M_S * C0_M_S)


@dataclass(frozen=True, slots=True)
class CavitySpec:
    """Rectangular parallel-plate PCB power/ground cavity geometry and material spec."""

    length_a_mm: float
    width_b_mm: float
    thickness_d_mm: float
    er: float = 4.2
    tan_delta: float = 0.018
    sigma_cu_s_m: float = 5.8e7
    max_mode_m: int = 12
    max_mode_n: int = 12

    def __post_init__(self) -> None:
        validate_positive_finite(self.length_a_mm, "length_a_mm")
        validate_positive_finite(self.width_b_mm, "width_b_mm")
        validate_positive_finite(self.thickness_d_mm, "thickness_d_mm")
        if not (math.isfinite(self.er) and self.er >= 1.0):
            raise ValueError("er must be finite and >= 1.0")
        if not (math.isfinite(self.tan_delta) and 0.0 <= self.tan_delta <= 0.5):
            raise ValueError("tan_delta must be finite and in [0.0, 0.5]")
        validate_positive_finite(self.sigma_cu_s_m, "sigma_cu_s_m")
        if type(self.max_mode_m) is not int or self.max_mode_m < 0:
            raise ValueError("max_mode_m must be an int >= 0")
        if type(self.max_mode_n) is not int or self.max_mode_n < 0:
            raise ValueError("max_mode_n must be an int >= 0")


@dataclass(frozen=True, slots=True)
class CavityPort:
    """Rectangular finite-area port on a power/ground cavity."""

    name: str
    x_mm: float
    y_mm: float
    wx_mm: float = 1.0
    wy_mm: float = 1.0

    def __post_init__(self) -> None:
        if not (math.isfinite(self.x_mm) and math.isfinite(self.y_mm)):
            raise ValueError(f"Port {self.name!r} coordinates must be finite")
        validate_positive_finite(self.wx_mm, f"{self.name}.wx_mm")
        validate_positive_finite(self.wy_mm, f"{self.name}.wy_mm")


def _static_capacitance_f(spec: CavitySpec) -> float:
    a_m = spec.length_a_mm * 1.0e-3
    b_m = spec.width_b_mm * 1.0e-3
    d_m = spec.thickness_d_mm * 1.0e-3
    return EPS0_F_M * spec.er * a_m * b_m / d_m


def _skin_depth_m(f_hz: np.ndarray | float, sigma_s_m: float) -> np.ndarray | float:
    f = np.asarray(f_hz, dtype=float)
    safe_f = np.maximum(f, 1.0)
    return 1.0 / np.sqrt(math.pi * safe_f * MU0_H_M * sigma_s_m)


def solve_cavity_modes(
    spec: CavitySpec, *, top_n: int = 12
) -> dict[str, Any]:
    """Compute exact TM_mn0 resonant frequencies and unloaded Q factors for a cavity."""
    a_m = spec.length_a_mm * 1.0e-3
    b_m = spec.width_b_mm * 1.0e-3
    d_m = spec.thickness_d_mm * 1.0e-3
    c_eff = C0_M_S / math.sqrt(spec.er)
    modes: list[dict[str, Any]] = []
    for m in range(spec.max_mode_m + 1):
        for n in range(spec.max_mode_n + 1):
            if m == 0 and n == 0:
                continue
            f_mn = 0.5 * c_eff * math.hypot(m / a_m, n / b_m)
            delta_s = float(_skin_depth_m(f_mn, spec.sigma_cu_s_m))
            loss_tot = spec.tan_delta + (delta_s / d_m)
            q_mn = (1.0 / loss_tot) if loss_tot > 0.0 else float("inf")
            modes.append(
                {
                    "m": m,
                    "n": n,
                    "f_res_hz": float(f_mn),
                    "f_res_ghz": float(f_mn * 1.0e-9),
                    "loss_factor": float(loss_tot),
                    "q_unloaded": float(q_mn),
                }
            )
    modes.sort(key=lambda item: item["f_res_hz"])
    return {
        "static_capacitance_f": float(_static_capacitance_f(spec)),
        "static_capacitance_pf": float(_static_capacitance_f(spec) * 1.0e12),
        "first_resonance_hz": float(modes[0]["f_res_hz"]) if modes else None,
        "modes": modes[: max(1, int(top_n))],
    }


def solve_cavity_impedance(
    f_hz: Sequence[float] | np.ndarray,
    spec: CavitySpec,
    ports: Sequence[CavityPort],
) -> dict[str, Any]:
    """Compute exact (F, P, P) complex impedance matrix Z(f) of a rectangular PCB cavity."""
    if not ports:
        raise ValueError("ports must be non-empty")
    f_arr = np.asarray(f_hz, dtype=float)
    if f_arr.ndim != 1 or f_arr.size < 1 or np.any(~np.isfinite(f_arr)) or np.any(f_arr <= 0.0):
        raise ValueError("f_hz must be a non-empty 1D array of positive finite frequencies")

    a_m = spec.length_a_mm * 1.0e-3
    b_m = spec.width_b_mm * 1.0e-3
    d_m = spec.thickness_d_mm * 1.0e-3
    n_ports = len(ports)
    for p in ports:
        if not (0.0 <= p.x_mm <= spec.length_a_mm and 0.0 <= p.y_mm <= spec.width_b_mm):
            raise ValueError(
                f"Port {p.name!r} at ({p.x_mm}, {p.y_mm}) mm is outside cavity "
                f"[0, {spec.length_a_mm}] x [0, {spec.width_b_mm}] mm"
            )

    px = np.array([p.x_mm * 1.0e-3 for p in ports], dtype=float)
    py = np.array([p.y_mm * 1.0e-3 for p in ports], dtype=float)
    wx = np.array([p.wx_mm * 1.0e-3 for p in ports], dtype=float)
    wy = np.array([p.wy_mm * 1.0e-3 for p in ports], dtype=float)

    m_vals = np.arange(spec.max_mode_m + 1, dtype=float)
    n_vals = np.arange(spec.max_mode_n + 1, dtype=float)
    c_m = np.where(m_vals == 0.0, 1.0, math.sqrt(2.0))
    c_n = np.where(n_vals == 0.0, 1.0, math.sqrt(2.0))
    k_xm = m_vals * math.pi / a_m
    k_yn = n_vals * math.pi / b_m

    # Port coupling vectors: psi_x[m, i], psi_y[n, i]
    # Note: np.sinc(u) = sin(pi * u) / (pi * u), so sinc(k * w / (2 * pi)) = sin(k*w/2)/(k*w/2).
    psi_x = (
        c_m[:, None]
        * np.cos(k_xm[:, None] * px[None, :])
        * np.sinc((k_xm[:, None] * wx[None, :]) / (2.0 * math.pi))
    )
    psi_y = (
        c_n[:, None]
        * np.cos(k_yn[:, None] * py[None, :])
        * np.sinc((k_yn[:, None] * wy[None, :]) / (2.0 * math.pi))
    )

    # Flatten (M+1)*(N+1) modes -> shape (K, P) and eigenvalue k_mn^2 shape (K,)
    psi_all = (psi_x[:, None, :] * psi_y[None, :, :]).reshape(-1, n_ports)
    k_mn_sq = (k_xm[:, None] ** 2 + k_yn[None, :] ** 2).reshape(-1)

    omega = 2.0 * math.pi * f_arr
    delta_s = _skin_depth_m(f_arr, spec.sigma_cu_s_m)
    loss_eff = spec.tan_delta + (delta_s / d_m)
    # Complex wave number squared k_c^2 = omega^2 * mu0 * eps0 * er * (1 - j * loss_eff)
    k_c_sq = (omega * omega) * (MU0_H_M * EPS0_F_M * spec.er) * (1.0 - 1j * loss_eff)

    # Denominator: (F, K) -> modal weight w_fk = j * omega * mu0 * d / (a * b * (k_mn^2 - k_c^2))
    prefactor = (1j * omega * MU0_H_M * d_m / (a_m * b_m))[:, None]
    denom = k_mn_sq[None, :] - k_c_sq[:, None]
    modal_w = prefactor / denom

    # Contract: Z[f, i, j] = sum_k modal_w[f, k] * psi_all[k, i] * psi_all[k, j]
    z_mat = np.einsum("fk,ki,kj->fij", modal_w, psi_all, psi_all, optimize=True)

    # Exact reciprocity and passivity audits.
    z_scale = max(float(np.max(np.abs(z_mat))), 1.0e-18)
    recip_err = float(np.max(np.abs(z_mat - np.swapaxes(z_mat, -1, -2))) / z_scale)
    herm = 0.5 * (z_mat + np.conj(np.swapaxes(z_mat, -1, -2)))
    min_eig = float(np.min(np.linalg.eigvalsh(herm)))
    passivity_ok = min_eig >= -1.0e-10 * z_scale

    z00_mag = np.abs(z_mat[:, 0, 0])
    peak_idx = int(np.argmax(z00_mag))
    mode_info = solve_cavity_modes(spec)

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "2D_Rectangular_Neumann_Cavity_TMmn0_Green_Function_with_Dielectric_and_Skin_Loss"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"cavity={spec.length_a_mm}x{spec.width_b_mm}x{spec.thickness_d_mm} mm, er={spec.er}",
            f"modes=(0..{spec.max_mode_m})x(0..{spec.max_mode_n}), ports={n_ports}",
        ),
        failure_conditions=(
            "Non-rectangular cutouts/split planes alter modal shapes",
            "Very thick dielectrics approaching half-wavelength violate TM_mn0 2D assumption",
        ),
        confidence_level="verified" if (passivity_ok and recip_err < 1.0e-10) else "screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": provenance["confidence_level"],
        "passed": bool(passivity_ok and recip_err < 1.0e-10),
        "f_hz": f_arr,
        "z_matrix": z_mat,
        "port_names": [p.name for p in ports],
        "max_z00_ohm": float(z00_mag[peak_idx]),
        "peak_z00_freq_hz": float(f_arr[peak_idx]),
        "reciprocity_rel_error": recip_err,
        "min_hermitian_eig_ohm": min_eig,
        "passivity_ok": bool(passivity_ok),
        "modes": mode_info["modes"],
        "static_capacitance_pf": mode_info["static_capacitance_pf"],
        "first_resonance_hz": mode_info["first_resonance_hz"],
        "provenance": provenance,
    }


def couple_cavity_with_decaps(
    f_hz: Sequence[float] | np.ndarray,
    z_cavity: np.ndarray,
    decaps: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Attach shunt RLC decoupling capacitors to cavity ports via exact admittance coupling."""
    f_arr = np.asarray(f_hz, dtype=float)
    z_mat = np.asarray(z_cavity, dtype=complex)
    n_f, n_p, n_p2 = z_mat.shape
    if n_p != n_p2 or n_f != f_arr.size:
        raise ValueError("z_cavity must have shape (len(f_hz), P, P)")

    omega = 2.0 * math.pi * f_arr
    y_load = np.zeros((n_f, n_p, n_p), dtype=complex)
    for d in decaps:
        p_idx = int(d["port_index"])
        if not (0 <= p_idx < n_p):
            raise ValueError(f"port_index {p_idx} out of range [0, {n_p - 1}]")
        c_f = validate_positive_finite(float(d["c_f"]), "c_f")
        esr = max(0.0, float(d.get("esr_ohm", 0.0)))
        esl = max(0.0, float(d.get("esl_h", 0.0)))
        z_cap = esr + 1j * omega * esl + 1.0 / (1j * omega * c_f)
        y_load[:, p_idx, p_idx] += 1.0 / z_cap

    eye = np.broadcast_to(np.eye(n_p, dtype=complex), (n_f, n_p, n_p))
    lhs = eye + z_mat @ y_load
    z_loaded = np.linalg.solve(lhs, z_mat)

    z00_before = np.abs(z_mat[:, 0, 0])
    z00_after = np.abs(z_loaded[:, 0, 0])
    max_before = float(np.max(z00_before))
    max_after = float(np.max(z00_after))
    suppression_db = (
        20.0 * math.log10(max_before / max(max_after, 1.0e-30))
        if max_before > 0.0
        else 0.0
    )
    z_scale = max(float(np.max(np.abs(z_loaded))), 1.0e-18)
    herm = 0.5 * (z_loaded + np.conj(np.swapaxes(z_loaded, -1, -2)))
    min_eig = float(np.min(np.linalg.eigvalsh(herm)))
    passivity_ok = min_eig >= -1.0e-10 * z_scale

    return {
        "z_loaded": z_loaded,
        "max_z00_before_ohm": max_before,
        "max_z00_after_ohm": max_after,
        "suppression_db": float(suppression_db),
        "passivity_ok": bool(passivity_ok),
        "min_hermitian_eig_ohm": min_eig,
    }


def optimize_cavity_decap_placement(
    f_hz: Sequence[float] | np.ndarray,
    spec: CavitySpec,
    target_port: CavityPort,
    candidate_ports: Sequence[CavityPort],
    *,
    c_f: float = 100.0e-9,
    esr_ohm: float = 0.05,
    esl_h: float = 0.5e-9,
    max_decaps: int = 3,
) -> dict[str, Any]:
    """Greedily place cavity decaps at candidate locations to suppress max |Z_00(f)|."""
    if not candidate_ports:
        raise ValueError("candidate_ports must be non-empty")
    all_ports = [target_port, *candidate_ports]
    cav = solve_cavity_impedance(f_hz, spec, all_ports)
    z_cav = cav["z_matrix"]
    chosen_indices: list[int] = []
    history: list[dict[str, Any]] = []
    baseline_max = float(cav["max_z00_ohm"])

    for _step in range(min(max_decaps, len(candidate_ports))):
        best_idx = -1
        best_max = float("inf")
        best_supp = 0.0
        for c_idx in range(1, len(all_ports)):
            if c_idx in chosen_indices:
                continue
            trial = [
                {"port_index": idx, "c_f": c_f, "esr_ohm": esr_ohm, "esl_h": esl_h}
                for idx in [*chosen_indices, c_idx]
            ]
            cpl = couple_cavity_with_decaps(f_hz, z_cav, trial)
            if cpl["max_z00_after_ohm"] < best_max:
                best_max = cpl["max_z00_after_ohm"]
                best_idx = c_idx
                best_supp = cpl["suppression_db"]
        if best_idx < 0:
            break
        chosen_indices.append(best_idx)
        history.append(
            {
                "port_name": all_ports[best_idx].name,
                "x_mm": all_ports[best_idx].x_mm,
                "y_mm": all_ports[best_idx].y_mm,
                "max_z00_ohm": float(best_max),
                "suppression_db": float(best_supp),
            }
        )

    final_max = history[-1]["max_z00_ohm"] if history else baseline_max
    return {
        "model_basis": "analytical",
        "confidence_level": cav["confidence_level"],
        "baseline_max_z00_ohm": baseline_max,
        "final_max_z00_ohm": float(final_max),
        "total_suppression_db": float(
            20.0 * math.log10(max(baseline_max, 1.0e-30) / max(final_max, 1.0e-30))
        ),
        "selected_ports": history,
        "provenance": cav["provenance"],
    }


def _board_bbox_mm(board: Any) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    outline = getattr(board, "outline", None)
    pts = getattr(outline, "exterior_mm", None) if outline is not None else None
    if pts:
        for item in pts:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                xs.append(float(item[0]))
                ys.append(float(item[1]))
    if len(xs) < 2:
        for p in getattr(board, "pads", ()) or ():
            xs.append(float(p.x_mm))
            ys.append(float(p.y_mm))
    if len(xs) < 2:
        return 0.0, 0.0, 100.0, 100.0
    return min(xs), min(ys), max(xs), max(ys)


def board_pdn_cavity_screening(
    board: Any,
    *,
    f_min_hz: float = 1.0e7,
    f_max_hz: float = 3.0e9,
    n_points: int = 120,
    max_mode_m: int = 8,
    max_mode_n: int = 8,
    tan_delta: float = 0.018,
) -> dict[str, Any]:
    """Screen board-level rectangular power/ground cavity resonances from stackup and outline."""
    x0, y0, x1, y1 = _board_bbox_mm(board)
    a_mm = max(x1 - x0, 1.0)
    b_mm = max(y1 - y0, 1.0)

    stackup = getattr(board, "stackup", ()) or ()
    d_mm = 0.2
    er = 4.2
    diel_assumed = True
    for lay in stackup:
        if str(getattr(lay, "kind", "")).lower() == "dielectric":
            t_m = float(getattr(lay, "thickness_m", 0.0) or 0.0)
            if t_m > 0.0:
                d_mm = t_m * 1.0e3
                er_val = getattr(lay, "permittivity", None)
                if er_val is not None and float(er_val) >= 1.0:
                    er = float(er_val)
                diel_assumed = False
                break

    spec = CavitySpec(
        length_a_mm=a_mm,
        width_b_mm=b_mm,
        thickness_d_mm=d_mm,
        er=er,
        tan_delta=tan_delta,
        max_mode_m=max_mode_m,
        max_mode_n=max_mode_n,
    )
    # Place probe port at board quarter-corner (excites both even and odd modes).
    probe = CavityPort("probe_q", x_mm=0.25 * a_mm, y_mm=0.25 * b_mm, wx_mm=1.0, wy_mm=1.0)
    f_hz = np.geomspace(f_min_hz, f_max_hz, max(16, int(n_points)))
    res = solve_cavity_impedance(f_hz, spec, [probe])
    res["board_name"] = str(getattr(board, "name", ""))
    res["cavity_mm"] = {"length_a_mm": a_mm, "width_b_mm": b_mm, "thickness_d_mm": d_mm}
    res["er"] = er
    res["dielectric_assumed"] = diel_assumed
    # Make JSON-safe summary copy of arrays
    res["f_hz"] = f_hz.tolist()
    res["z00_mag_ohm"] = np.abs(res.pop("z_matrix")[:, 0, 0]).tolist()
    return res


__all__ = [
    "CavityPort",
    "CavitySpec",
    "board_pdn_cavity_screening",
    "couple_cavity_with_decaps",
    "optimize_cavity_decap_placement",
    "solve_cavity_impedance",
    "solve_cavity_modes",
]
