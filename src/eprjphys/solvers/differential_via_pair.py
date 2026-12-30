"""Coupled differential via-pair transition S-parameter model & antipad optimizer.

Models a high-speed differential via pair crossing reference planes using an exact
``(2 + n_gnd) x (2 + n_gnd)`` Grover/Neumann partial inductance matrix (signal pair plus
symmetric ground-stitching return vias), coaxial/twin-axial antipad capacitances,
residual backdrill stub quarter-wave loading, and passive five-section ABCD cascading.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite

MU0 = 4.0e-7 * math.pi
EPS0 = 8.8541878128e-12
C0 = 299_792_458.0


@dataclass(frozen=True, slots=True)
class DiffViaPairSpec:
    """Geometric and dielectric specification for a coupled differential via pair."""

    pitch_mm: float = 0.80
    drill_mm: float = 0.25
    pad_mm: float = 0.45
    antipad_mm: float = 0.90
    active_length_mm: float = 0.80
    stub_length_mm: float = 0.60
    er: float = 4.0
    tan_delta: float = 0.015
    n_planes: int = 4
    n_gnd_stitch_vias: int = 2
    gnd_stitch_radius_mm: float = 1.0
    z_diff_ref_ohm: float = 100.0

    def __post_init__(self) -> None:
        for name in (
            "pitch_mm", "drill_mm", "pad_mm", "antipad_mm",
            "active_length_mm", "er", "gnd_stitch_radius_mm", "z_diff_ref_ohm",
        ):
            validate_positive_finite(float(getattr(self, name)), name)
        if self.er < 1.0:
            raise ValueError("er must be >= 1.0")
        if self.antipad_mm <= self.pad_mm:
            raise ValueError("antipad_mm must be > pad_mm")
        if self.pitch_mm <= self.drill_mm:
            raise ValueError("pitch_mm must be > drill_mm")
        if not (math.isfinite(self.stub_length_mm) and self.stub_length_mm >= 0.0):
            raise ValueError("stub_length_mm must be finite and >= 0")
        if not (math.isfinite(self.tan_delta) and self.tan_delta >= 0.0):
            raise ValueError("tan_delta must be finite and >= 0")
        if self.n_planes < 2:
            raise ValueError("n_planes must be >= 2")
        if self.n_gnd_stitch_vias < 0:
            raise ValueError("n_gnd_stitch_vias must be >= 0")


def _partial_self_inductance_h(length_m: float, radius_m: float) -> float:
    """Grover straight cylindrical conductor partial self-inductance (H)."""
    if length_m <= 0.0:
        return 0.0
    ratio = length_m / max(radius_m, 1.0e-12)
    return float((MU0 * length_m / (2.0 * math.pi)) * (math.log(2.0 * ratio) - 0.75))


def _partial_mutual_inductance_h(length_m: float, dist_m: float) -> float:
    """Exact Neumann parallel filament mutual inductance (H)."""
    if length_m <= 0.0:
        return 0.0
    d = max(dist_m, 1.0e-12)
    r = math.sqrt(length_m * length_m + d * d)
    term = length_m * math.log((length_m + r) / d) - r + d
    return float(max(0.0, (MU0 / (2.0 * math.pi)) * term))


def assemble_via_partial_inductance_matrix(spec: DiffViaPairSpec) -> np.ndarray:
    """Assemble symmetric ``(2 + n_gnd) x (2 + n_gnd)`` Grover/Neumann inductance matrix (H)."""
    h_act = spec.active_length_mm * 1.0e-3
    r_barrel = 0.5 * spec.drill_mm * 1.0e-3
    min_dist = spec.drill_mm * 1.0e-3
    p_m = spec.pitch_mm * 1.0e-3
    r_gnd = spec.gnd_stitch_radius_mm * 1.0e-3

    coords: list[tuple[float, float]] = [(-0.5 * p_m, 0.0), (0.5 * p_m, 0.0)]
    n_gnd = spec.n_gnd_stitch_vias
    if n_gnd == 2:
        # Flanking symmetric pair normal to signal-via axis.
        angles = [0.5 * math.pi, 1.5 * math.pi]
    else:
        angles = [2.0 * math.pi * k / max(n_gnd, 1) for k in range(n_gnd)]
    for ang in angles:
        coords.append((r_gnd * math.cos(ang), r_gnd * math.sin(ang)))

    n_tot = len(coords)
    l_mat = np.zeros((n_tot, n_tot), dtype=float)
    l_self = max(1.0e-13, _partial_self_inductance_h(h_act, r_barrel))
    for i in range(n_tot):
        l_mat[i, i] = l_self
        xi, yi = coords[i]
        for j in range(i + 1, n_tot):
            xj, yj = coords[j]
            dist = max(min_dist, math.hypot(xi - xj, yi - yj))
            m_ij = min(_partial_mutual_inductance_h(h_act, dist), 0.99 * l_self)
            l_mat[i, j] = m_ij
            l_mat[j, i] = m_ij
    return l_mat


def extract_diff_via_lumped_rlc(spec: DiffViaPairSpec) -> dict[str, Any]:
    """Extract odd/even/differential parasitic L, C, SPD check, stub notch, and active Z_diff."""
    h_act = spec.active_length_mm * 1.0e-3
    h_stub = spec.stub_length_mm * 1.0e-3
    r_barrel = 0.5 * spec.drill_mm * 1.0e-3
    r_pad = 0.5 * spec.pad_mm * 1.0e-3
    r_anti = 0.5 * spec.antipad_mm * 1.0e-3
    p_m = spec.pitch_mm * 1.0e-3

    # Exact (2 + n_gnd) x (2 + n_gnd) Grover/Neumann partial inductance matrix.
    l_mat = assemble_via_partial_inductance_matrix(spec)
    min_eig = float(np.min(np.linalg.eigvalsh(l_mat)))
    l_matrix_spd = min_eig > 0.0

    n_gnd = spec.n_gnd_stitch_vias
    i_odd = np.zeros(2 + n_gnd, dtype=float)
    i_odd[0] = 1.0
    i_odd[1] = -1.0
    l_diff = float(i_odd @ l_mat @ i_odd)
    l_odd = max(1.0e-13, 0.5 * l_diff)

    if n_gnd > 0:
        i_cm = np.zeros(2 + n_gnd, dtype=float)
        i_cm[0] = 0.5
        i_cm[1] = 0.5
        i_cm[2:] = -1.0 / n_gnd
        l_cm = max(1.0e-13, float(i_cm @ l_mat @ i_cm))
        l_even = 2.0 * l_cm
    else:
        l_cm = max(1.0e-13, 0.5 * float(l_mat[0, 0] + l_mat[0, 1]))
        l_even = 2.0 * l_cm

    # Plane-passage coaxial pad-to-antipad capacitance per via (active + stub).
    c_anti_per_m = 2.0 * math.pi * EPS0 * spec.er / math.log(max(r_anti / r_pad, 1.05))
    plane_eff_height = min(h_act, spec.n_planes * 0.14e-3)
    c_gnd_act = c_anti_per_m * plane_eff_height
    c_gnd_stub = c_anti_per_m * (0.5 * h_stub) if h_stub > 0.0 else 0.0

    # Twin-axial barrel-to-barrel mutual capacitance.
    acosh_arg = max(p_m / (2.0 * r_barrel), 1.05)
    c_mut_per_m = math.pi * EPS0 * spec.er / math.acosh(acosh_arg)
    c_mut_act = c_mut_per_m * h_act
    c_mut_stub = c_mut_per_m * h_stub

    # Active-section impedance (excludes stub C, which is modeled explicitly as open T-line).
    c_odd_act = c_gnd_act + 2.0 * c_mut_act
    c_odd_stub = c_gnd_stub + 2.0 * c_mut_stub
    c_even_act = c_gnd_act

    z_odd_via = math.sqrt(l_odd / max(c_odd_act, 1.0e-18))
    z_diff_via = 2.0 * z_odd_via
    z_even_via = math.sqrt(l_even / max(c_even_act, 1.0e-18))

    f_stub_notch = (
        C0 / (4.0 * h_stub * math.sqrt(spec.er)) if h_stub > 1.0e-6 else float("inf")
    )

    return {
        "l_odd_nh": l_odd * 1.0e9,
        "l_even_nh": l_even * 1.0e9,
        "l_cm_nh": l_cm * 1.0e9,
        "l_diff_nh": 2.0 * l_odd * 1.0e9,
        "l_matrix_spd": l_matrix_spd,
        "l_matrix_min_eig_nh": min_eig * 1.0e9,
        "c_odd_active_pf": c_odd_act * 1.0e12,
        "c_odd_stub_pf": c_odd_stub * 1.0e12,
        "c_odd_total_pf": (c_odd_act + c_odd_stub) * 1.0e12,
        "c_even_active_pf": c_even_act * 1.0e12,
        "z_odd_via_ohm": z_odd_via,
        "z_diff_via_ohm": z_diff_via,
        "z_even_via_ohm": z_even_via,
        "stub_notch_hz": f_stub_notch,
        "n_gnd_stitch_vias": n_gnd,
    }


def evaluate_diff_via_sparams(
    spec: DiffViaPairSpec,
    *,
    f_min_hz: float = 1.0e8,
    f_max_hz: float = 3.0e10,
    n_points: int = 160,
    f_nyquist_hz: float = 14.0e9,
) -> dict[str, Any]:
    """Compute passive differential transition S_dd11/S_dd21 via pi-network + open stub."""
    validate_positive_finite(f_min_hz, "f_min_hz")
    validate_positive_finite(f_max_hz, "f_max_hz")
    if f_max_hz <= f_min_hz:
        raise ValueError("f_max_hz must be > f_min_hz")
    lumped = extract_diff_via_lumped_rlc(spec)
    f_hz = np.geomspace(f_min_hz, f_max_hz, max(32, int(n_points)))
    omega = 2.0 * math.pi * f_hz

    z0_odd = 0.5 * spec.z_diff_ref_ohm
    l_odd = lumped["l_odd_nh"] * 1.0e-9
    c_half = 0.5 * lumped["c_odd_active_pf"] * 1.0e-12

    # Copper skin-effect resistance on via barrel (ensures strict passivity).
    r_skin = 0.02 * np.sqrt(f_hz / 1.0e9)
    z_ser = r_skin + 1j * omega * l_odd
    y_shunt = 1j * omega * c_half + (omega * c_half * spec.tan_delta)

    # Open-circuited transmission-line stub loading at midpoint (quarter-wave notch).
    h_stub = spec.stub_length_mm * 1.0e-3
    if h_stub > 1.0e-6:
        z_stub_char = max(15.0, lumped["z_odd_via_ohm"])
        alpha_stub = 0.5 * (omega / C0) * math.sqrt(spec.er) * spec.tan_delta
        beta_stub = (omega / C0) * math.sqrt(spec.er)
        gamma_l = (alpha_stub + 1j * beta_stub) * h_stub
        y_stub = (1.0 / z_stub_char) * np.tanh(gamma_l)
    else:
        y_stub = np.zeros_like(f_hz, dtype=complex)

    # Cascade: Shunt(y_shunt) -> Series(z_ser/2) -> Shunt(y_stub)
    #          -> Series(z_ser/2) -> Shunt(y_shunt)
    s11 = np.empty_like(f_hz, dtype=complex)
    s21 = np.empty_like(f_hz, dtype=complex)
    for i in range(f_hz.size):
        ys = y_shunt[i]
        zs2 = 0.5 * z_ser[i]
        yst = y_stub[i]
        m = np.array([[1.0, 0.0], [ys, 1.0]], dtype=complex)
        m = m @ np.array([[1.0, zs2], [0.0, 1.0]], dtype=complex)
        m = m @ np.array([[1.0, 0.0], [yst, 1.0]], dtype=complex)
        m = m @ np.array([[1.0, zs2], [0.0, 1.0]], dtype=complex)
        m = m @ np.array([[1.0, 0.0], [ys, 1.0]], dtype=complex)
        a, b, c, d = m[0, 0], m[0, 1], m[1, 0], m[1, 1]
        denom = a + b / z0_odd + c * z0_odd + d
        s11[i] = (a + b / z0_odd - c * z0_odd - d) / denom
        s21[i] = 2.0 / denom

    s11_mag = np.abs(s11)
    s21_mag = np.abs(s21)
    power_sum = s11_mag * s11_mag + s21_mag * s21_mag
    passivity_ok = bool(np.max(power_sum) <= 1.0 + 1.0e-9)

    s11_db = 20.0 * np.log10(np.maximum(s11_mag, 1.0e-12))
    s21_db = 20.0 * np.log10(np.maximum(s21_mag, 1.0e-12))

    in_band = f_hz <= float(f_nyquist_hz)
    if not np.any(in_band):
        in_band[0] = True
    worst_rl_db = float(np.max(s11_db[in_band]))
    worst_il_db = float(np.min(s21_db[in_band]))

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Grover_Neumann_Matrix_Pi_Network_with_Open_Stub_TLine",
        material_basis="user_override",
        validity_bounds=(
            f"pitch={spec.pitch_mm} mm, antipad={spec.antipad_mm} mm, "
            f"stub={spec.stub_length_mm} mm",
            f"passivity_max_power={float(np.max(power_sum)):.6f}",
        ),
        failure_conditions=(
            "Full-wave cavity resonances between non-stitched power/ground planes above ~25 GHz",
            "Non-uniform antipad oval cutouts or asymmetric via-to-trace breakout pads",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "passivity_ok": passivity_ok,
        "max_power_sum": float(np.max(power_sum)),
        "lumped": lumped,
        "z_diff_ref_ohm": spec.z_diff_ref_ohm,
        "f_nyquist_hz": float(f_nyquist_hz),
        "worst_s_dd11_db_in_band": worst_rl_db,
        "worst_s_dd21_db_in_band": worst_il_db,
        "passed": bool(passivity_ok and worst_rl_db <= -15.0 and worst_il_db >= -1.0),
        "f_hz": f_hz.tolist(),
        "s_dd11_db": s11_db.tolist(),
        "s_dd21_db": s21_db.tolist(),
        "provenance": provenance,
    }


def optimize_diff_via_antipad(
    base_spec: DiffViaPairSpec,
    *,
    antipad_candidates_mm: Sequence[float] = (0.70, 0.85, 1.00, 1.15, 1.30, 1.50, 1.75),
    f_nyquist_hz: float = 14.0e9,
) -> dict[str, Any]:
    """Sweep antipad diameter to minimize in-band return loss |S_dd11|."""
    rows: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for ap in antipad_candidates_mm:
        if float(ap) <= base_spec.pad_mm:
            continue
        cand = DiffViaPairSpec(
            pitch_mm=base_spec.pitch_mm,
            drill_mm=base_spec.drill_mm,
            pad_mm=base_spec.pad_mm,
            antipad_mm=float(ap),
            active_length_mm=base_spec.active_length_mm,
            stub_length_mm=base_spec.stub_length_mm,
            er=base_spec.er,
            tan_delta=base_spec.tan_delta,
            n_planes=base_spec.n_planes,
            n_gnd_stitch_vias=base_spec.n_gnd_stitch_vias,
            gnd_stitch_radius_mm=base_spec.gnd_stitch_radius_mm,
            z_diff_ref_ohm=base_spec.z_diff_ref_ohm,
        )
        ev = evaluate_diff_via_sparams(cand, f_nyquist_hz=f_nyquist_hz, n_points=96)
        row = {
            "antipad_mm": float(ap),
            "z_diff_via_ohm": ev["lumped"]["z_diff_via_ohm"],
            "worst_s_dd11_db": ev["worst_s_dd11_db_in_band"],
            "worst_s_dd21_db": ev["worst_s_dd21_db_in_band"],
            "passed": ev["passed"],
        }
        rows.append(row)
        if best is None or row["worst_s_dd11_db"] < best["worst_s_dd11_db"]:
            best = row
    if not rows:
        raise ValueError("No antipad_candidates_mm strictly exceed pad_mm")
    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "z_diff_ref_ohm": base_spec.z_diff_ref_ohm,
        "recommended": best,
        "sweep": rows,
    }


def board_diff_via_pair_audit(
    board: Any,
    pos_net: str,
    neg_net: str,
    *,
    z_diff_ref_ohm: float = 100.0,
    f_nyquist_hz: float = 14.0e9,
    ground_nets: Sequence[str] = ("GND", "DGND", "AGND", "PGND"),
) -> dict[str, Any]:
    """Audit nearest via pairs on ``pos_net``/``neg_net`` including nearby GND stitching vias."""
    vias = list(getattr(board, "vias", ()) or ())
    pos_vias = [v for v in vias if str(getattr(v, "net", "")) == pos_net]
    neg_vias = [v for v in vias if str(getattr(v, "net", "")) == neg_net]
    gnd_set = {g.upper() for g in ground_nets}
    gnd_vias = [v for v in vias if str(getattr(v, "net", "")).upper() in gnd_set]

    stackup = list(getattr(board, "stackup", ()) or ())
    total_h_mm = sum(float(getattr(lay, "thickness_m", 0.0) or 0.0) * 1e3 for lay in stackup)
    if total_h_mm <= 0.0:
        total_h_mm = 1.6
    n_planes = max(
        2, sum(1 for lay in stackup if str(getattr(lay, "kind", "")).lower() == "copper")
    )

    pairs: list[dict[str, Any]] = []
    for pv in pos_vias:
        if not neg_vias:
            break
        nv = min(
            neg_vias,
            key=lambda v: math.hypot(v.x_mm - pv.x_mm, v.y_mm - pv.y_mm),
        )
        pitch_mm = math.hypot(nv.x_mm - pv.x_mm, nv.y_mm - pv.y_mm)
        drill_mm = max(0.10, 0.5 * (float(pv.drill_mm) + float(nv.drill_mm)))
        if pitch_mm <= drill_mm:
            continue
        pad_mm = max(drill_mm + 0.05, 0.5 * (float(pv.pad_mm) + float(nv.pad_mm)))
        antipad_mm = max(pad_mm + 0.30, pad_mm * 1.8)
        cx, cy = 0.5 * (pv.x_mm + nv.x_mm), 0.5 * (pv.y_mm + nv.y_mm)
        nearby_gnd = [
            math.hypot(gv.x_mm - cx, gv.y_mm - cy)
            for gv in gnd_vias
            if math.hypot(gv.x_mm - cx, gv.y_mm - cy) <= 3.0 * pitch_mm
        ]
        n_stitch = len(nearby_gnd)
        r_gnd = float(np.mean(nearby_gnd)) if nearby_gnd else max(pitch_mm, 1.0)
        spec = DiffViaPairSpec(
            pitch_mm=pitch_mm,
            drill_mm=drill_mm,
            pad_mm=pad_mm,
            antipad_mm=antipad_mm,
            active_length_mm=max(0.2, 0.65 * total_h_mm),
            stub_length_mm=max(0.0, 0.35 * total_h_mm),
            n_planes=n_planes,
            n_gnd_stitch_vias=n_stitch,
            gnd_stitch_radius_mm=max(drill_mm, r_gnd),
            z_diff_ref_ohm=z_diff_ref_ohm,
        )
        ev = evaluate_diff_via_sparams(spec, f_nyquist_hz=f_nyquist_hz, n_points=96)
        pairs.append(
            {
                "center_mm": [cx, cy],
                "pitch_mm": pitch_mm,
                "drill_mm": drill_mm,
                "pad_mm": pad_mm,
                "n_gnd_stitch_vias": n_stitch,
                "z_diff_via_ohm": ev["lumped"]["z_diff_via_ohm"],
                "l_odd_nh": ev["lumped"]["l_odd_nh"],
                "l_cm_nh": ev["lumped"]["l_cm_nh"],
                "worst_s_dd11_db": ev["worst_s_dd11_db_in_band"],
                "worst_s_dd21_db": ev["worst_s_dd21_db_in_band"],
                "passed": ev["passed"],
            }
        )

    return {
        "board_name": str(getattr(board, "name", "")),
        "pos_net": pos_net,
        "neg_net": neg_net,
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "pair_count": len(pairs),
        "pairs": pairs,
    }


__all__ = [
    "DiffViaPairSpec",
    "assemble_via_partial_inductance_matrix",
    "board_diff_via_pair_audit",
    "evaluate_diff_via_sparams",
    "extract_diff_via_lumped_rlc",
    "optimize_diff_via_antipad",
]
