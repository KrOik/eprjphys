"""Decoupling capacitor bank PDN impedance analyzer & greedy synthesizer.

Models a linear passive PDN rail across ``f_min_hz .. f_max_hz`` (log-spaced)
consisting of:
- A VRM branch ``Z_vrm(f) = R_vrm + j*omega*L_vrm`` (optional open-circuit via
  ``math.inf`` for analytical capacitor-only tests),
- Optional interplane PCB capacitance ``C_plane``,
- A parallel bank of generic ceramic/polymer decoupling capacitor candidates
  ``Z_k(f) = ESR_k + j*omega*(ESL_k + L_mount_k) + 1 / (j*omega*C_k)``.

Verifies strict passivity ``Re(Y_total(f)) >= -1e-12`` across all bins
(``verified`` linear passive network), detects all local anti-resonance peaks,
and runs a greedy synthesizer selecting capacitor counts to meet a target
impedance ``z_target_ohm`` within ``max_total_caps``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class DecapCandidate:
    """Generic decoupling capacitor preset (no vendor part numbers)."""

    name: str
    capacitance_uf: float
    esr_ohm: float
    esl_nh: float
    mount_l_nh: float = 0.6


DEFAULT_DECAP_LIBRARY: tuple[DecapCandidate, ...] = (
    DecapCandidate("bulk_100uf", 100.0, 0.020, 3.0, 1.2),
    DecapCandidate("mid_22uf", 22.0, 0.012, 1.2, 0.8),
    DecapCandidate("mid_4p7uf", 4.7, 0.015, 0.8, 0.7),
    DecapCandidate("hf_1uf", 1.0, 0.025, 0.6, 0.6),
    DecapCandidate("hf_100nf", 0.1, 0.050, 0.45, 0.5),
    DecapCandidate("uhf_10nf", 0.01, 0.090, 0.40, 0.45),
    DecapCandidate("uhf_1nf", 0.001, 0.150, 0.35, 0.40),
)


def _candidate_admittance(cap: DecapCandidate, omega: np.ndarray) -> np.ndarray:
    c_f = cap.capacitance_uf * 1.0e-6
    l_h = (cap.esl_nh + cap.mount_l_nh) * 1.0e-9
    z = cap.esr_ohm + 1j * (omega * l_h - 1.0 / (omega * c_f))
    return 1.0 / z


def _find_antiresonance_peaks(
    freqs_hz: np.ndarray, z_mag: np.ndarray, min_rel_prominence: float = 0.05
) -> list[dict[str, float]]:
    peaks: list[dict[str, float]] = []
    if z_mag.size < 3:
        return peaks
    for i in range(1, z_mag.size - 1):
        val = float(z_mag[i])
        if val > float(z_mag[i - 1]) and val > float(z_mag[i + 1]):
            left_min = float(np.min(z_mag[:i]))
            right_min = float(np.min(z_mag[i + 1 :]))
            prom = val - max(left_min, right_min)
            if prom >= min_rel_prominence * val:
                peaks.append({"f_mhz": float(freqs_hz[i] * 1e-6), "z_ohm": val})
    return peaks


def evaluate_pdn_decap_bank(
    counts: Mapping[str, int],
    *,
    library: Sequence[DecapCandidate] = DEFAULT_DECAP_LIBRARY,
    r_vrm_ohm: float = 0.005,
    l_vrm_nh: float = 150.0,
    c_plane_pf: float = 500.0,
    z_target_ohm: float = 0.05,
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 5.0e8,
    n_points: int = 300,
) -> dict[str, Any]:
    """Evaluate impedance profile, passivity, and anti-resonances of a PDN decap bank."""
    if f_min_hz <= 0.0 or f_max_hz <= f_min_hz:
        raise ValueError("Require 0 < f_min_hz < f_max_hz")
    if z_target_ohm <= 0.0:
        raise ValueError("z_target_ohm must be positive")
    if c_plane_pf < 0.0:
        raise ValueError("c_plane_pf must be non-negative")
    if not library:
        raise ValueError("library must not be empty")

    freqs = np.geomspace(f_min_hz, f_max_hz, n_points)
    omega = 2.0 * math.pi * freqs

    if math.isinf(r_vrm_ohm) or math.isinf(l_vrm_nh):
        y_tot = np.zeros_like(freqs, dtype=np.complex128)
    else:
        z_vrm = r_vrm_ohm + 1j * omega * (l_vrm_nh * 1.0e-9)
        y_tot = 1.0 / z_vrm

    if c_plane_pf > 0.0:
        y_tot = y_tot + 1j * omega * (c_plane_pf * 1.0e-12)

    by_name = {c.name: c for c in library}
    total_caps = 0
    for name, n_val in counts.items():
        if n_val < 0:
            raise ValueError(f"Negative capacitor count for {name!r}")
        if n_val == 0:
            continue
        if name not in by_name:
            raise ValueError(f"Unknown capacitor preset: {name!r}")
        y_tot = y_tot + int(n_val) * _candidate_admittance(by_name[name], omega)
        total_caps += int(n_val)

    min_re_y = float(np.min(y_tot.real))
    passive = min_re_y >= -1.0e-12
    z_pdn = 1.0 / y_tot
    z_mag = np.abs(z_pdn)
    max_idx = int(np.argmax(z_mag))
    max_z = float(z_mag[max_idx])
    f_max_z_mhz = float(freqs[max_idx] * 1e-6)
    violations = int(np.sum(z_mag > z_target_ohm))
    peaks = _find_antiresonance_peaks(freqs, z_mag)

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Parallel_RLC_Decap_Bank_VRM_PlaneCap_Exact_Admittance",
        material_basis="generic_decap_rlc_presets",
        validity_bounds=(
            f"min_re_y={min_re_y:.3e} S, passive={passive}, n_points={n_points}",
            "Excludes spatial PCB plane cavity modes and trace spreading inductance",
        ),
        failure_conditions=(
            "Above ~300-500 MHz, distributed cavity resonance deviates from lumped C_plane",
            "DC bias derating of ceramic caps is not applied automatically here",
        ),
        confidence_level="verified" if passive else "screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(passive),
        "min_re_y_s": min_re_y,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified" if passive else "screen_only",
        "passive": passive,
        "min_re_y_s": min_re_y,
        "z_target_ohm": float(z_target_ohm),
        "compliant": bool(max_z <= z_target_ohm),
        "max_z_ohm": max_z,
        "f_at_max_z_mhz": f_max_z_mhz,
        "violation_bins": violations,
        "total_caps": total_caps,
        "counts": {c.name: int(counts.get(c.name, 0)) for c in library if counts.get(c.name, 0)},
        "antiresonance_peaks": peaks,
        "freqs_mhz": [float(f * 1e-6) for f in freqs],
        "z_mag_ohm": [float(z) for z in z_mag],
        "provenance": prov,
    }


def synthesize_decap_bank(
    *,
    z_target_ohm: float = 0.05,
    r_vrm_ohm: float = 0.005,
    l_vrm_nh: float = 150.0,
    c_plane_pf: float = 500.0,
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 3.0e8,
    n_points: int = 240,
    max_total_caps: int = 40,
    library: Sequence[DecapCandidate] = DEFAULT_DECAP_LIBRARY,
) -> dict[str, Any]:
    """Greedily synthesize decoupling capacitor counts to meet ``z_target_ohm``."""
    if max_total_caps < 1:
        raise ValueError("max_total_caps must be >= 1")
    if z_target_ohm <= 0.0:
        raise ValueError("z_target_ohm must be positive")
    if f_min_hz <= 0.0 or f_max_hz <= f_min_hz:
        raise ValueError("Require 0 < f_min_hz < f_max_hz")

    freqs = np.geomspace(f_min_hz, f_max_hz, n_points)
    omega = 2.0 * math.pi * freqs
    y_base = 1.0 / (r_vrm_ohm + 1j * omega * (l_vrm_nh * 1.0e-9))
    if c_plane_pf > 0.0:
        y_base = y_base + 1j * omega * (c_plane_pf * 1.0e-12)

    y_cands = np.vstack([_candidate_admittance(c, omega) for c in library])
    y_cur = y_base.copy()
    counts = [0] * len(library)

    before_eval = evaluate_pdn_decap_bank(
        {},
        library=library,
        r_vrm_ohm=r_vrm_ohm,
        l_vrm_nh=l_vrm_nh,
        c_plane_pf=c_plane_pf,
        z_target_ohm=z_target_ohm,
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
    )

    for _step in range(max_total_caps):
        z_mag = 1.0 / np.abs(y_cur)
        worst_val = float(np.max(z_mag))
        if worst_val <= z_target_ohm:
            break
        # Score each candidate by reduction of peak-violation excess + worst-case Z.
        best_idx = 0
        best_score = float("inf")
        for k in range(len(library)):
            z_try = 1.0 / np.abs(y_cur + y_cands[k])
            excess = np.maximum(0.0, z_try - z_target_ohm)
            score = float(np.max(z_try)) + 0.25 * float(np.sum(excess) / n_points)
            if score < best_score:
                best_score = score
                best_idx = k
        counts[best_idx] += 1
        y_cur = y_cur + y_cands[best_idx]

    count_map = {library[k].name: counts[k] for k in range(len(library)) if counts[k] > 0}
    after_eval = evaluate_pdn_decap_bank(
        count_map,
        library=library,
        r_vrm_ohm=r_vrm_ohm,
        l_vrm_nh=l_vrm_nh,
        c_plane_pf=c_plane_pf,
        z_target_ohm=z_target_ohm,
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
    )

    return {
        **after_eval,
        "before_max_z_ohm": before_eval["max_z_ohm"],
        "before_violation_bins": before_eval["violation_bins"],
        "max_total_caps": max_total_caps,
        "peak_reduction_ratio": (
            before_eval["max_z_ohm"] / max(after_eval["max_z_ohm"], 1e-12)
        ),
    }
