"""Mixed-mode 4-port differential S-parameter, intra-pair skew & CMRR analyzer.

Transforms a single-ended 4-port S-matrix ordered ``[1_p, 1_n, 2_p, 2_n]`` into
mixed-mode ports ``[d1, d2, c1, c2]`` via the exact unitary matrix ``M``
(preserving singular values to machine precision).

Pairs with ``mtl_coupled_bus`` to sweep coupled differential microstrip pairs
with exact far-end intra-pair skew phase rotation, reporting ``S_dd21``,
``S_dd11``, ``S_cc21``, ``S_cd21``, ``CMRR = S_dd21 - S_cd21``, insertion-loss
deviation (``ILD`` RMS), passivity, and reciprocity.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.mtl_coupled_bus import build_microstrip_bus_rlgc, solve_mtl_sparameters
from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_M_UNITARY = (1.0 / math.sqrt(2.0)) * np.array(
    [
        [1.0, -1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, -1.0],
        [1.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 1.0],
    ],
    dtype=np.complex128,
)


def se4_to_mixed_mode(s_se: np.ndarray) -> np.ndarray:
    """Apply exact unitary single-ended ``[1p,1n,2p,2n]`` -> mixed ``[d1,d2,c1,c2]`` transform."""
    arr = np.asarray(s_se, dtype=np.complex128)
    if arr.shape != (4, 4):
        raise ValueError("s_se must have shape (4, 4)")
    return _M_UNITARY @ arr @ _M_UNITARY.conj().T


@dataclass(frozen=True)
class DiffPairMixedModeSpec:
    """Geometry, dielectric, skew, and sweep parameters for a differential pair."""

    length_mm: float = 100.0
    width_mm: float = 0.15
    spacing_mm: float = 0.20
    height_mm: float = 0.12
    er: float = 3.8
    loss_tangent: float = 0.01
    skew_ps: float = 0.0
    z_diff_ohm: float = 100.0
    f_min_ghz: float = 0.1
    f_max_ghz: float = 20.0
    n_freqs: int = 80


def analyze_diff_pair_mixed_mode(spec: DiffPairMixedModeSpec) -> dict[str, Any]:
    """Sweep coupled differential pair S-parameters and mixed-mode conversion."""
    if spec.length_mm <= 0.0 or spec.width_mm <= 0.0 or spec.height_mm <= 0.0:
        raise ValueError("length_mm, width_mm, and height_mm must be positive")
    if spec.spacing_mm <= 0.0 or spec.er < 1.0 or spec.z_diff_ohm <= 0.0:
        raise ValueError("Invalid spacing_mm, er, or z_diff_ohm")
    if spec.f_min_ghz <= 0.0 or spec.f_max_ghz <= spec.f_min_ghz or spec.n_freqs < 4:
        raise ValueError("Invalid frequency sweep range")
    if spec.skew_ps < 0.0:
        raise ValueError("skew_ps must be non-negative")

    freqs_ghz = np.linspace(spec.f_min_ghz, spec.f_max_ghz, spec.n_freqs)
    freqs_hz = freqs_ghz * 1.0e9
    z0_se = 0.5 * spec.z_diff_ohm
    length_m = spec.length_mm * 1.0e-3
    skew_s = spec.skew_ps * 1.0e-12

    s_dd21_db: list[float] = []
    s_dd11_db: list[float] = []
    s_cc21_db: list[float] = []
    s_cd21_db: list[float] = []
    cmrr_db: list[float] = []

    max_sv = 0.0
    max_recip = 0.0
    max_unitary_err = 0.0
    max_scd21_lin = 0.0

    def to_db(val: float) -> float:
        return 20.0 * math.log10(max(val, 1.0e-15))

    for f_hz in freqs_hz:
        r_m, l_m, g_m, c_m, _ = build_microstrip_bus_rlgc(
            2,
            width_mm=spec.width_mm,
            spacing_mm=spec.spacing_mm,
            height_mm=spec.height_mm,
            er=spec.er,
            tan_d=spec.loss_tangent,
            freq_hz=float(f_hz),
        )
        mtl = solve_mtl_sparameters(
            r_m, l_m, g_m, c_m, length_m=length_m, freq_hz=float(f_hz), z0_ohm=z0_se
        )
        s_se = np.asarray(mtl["s_matrix"], dtype=np.complex128)
        if skew_s > 0.0:
            ph = cmath.exp(-1j * 2.0 * math.pi * float(f_hz) * skew_s)
            p_mat = np.diag([1.0, 1.0, 1.0, ph])
            s_se = p_mat @ s_se @ p_mat

        s_mm = se4_to_mixed_mode(s_se)
        sv_se = np.linalg.svd(s_se, compute_uv=False)
        sv_mm = np.linalg.svd(s_mm, compute_uv=False)
        max_unitary_err = max(max_unitary_err, float(np.max(np.abs(sv_se - sv_mm))))
        max_sv = max(max_sv, float(np.max(sv_mm)))
        max_recip = max(max_recip, float(np.max(np.abs(s_mm - s_mm.T))))

        dd21 = abs(s_mm[1, 0])
        dd11 = abs(s_mm[0, 0])
        cc21 = abs(s_mm[3, 2])
        cd21 = abs(s_mm[3, 0])
        max_scd21_lin = max(max_scd21_lin, cd21)

        s_dd21_db.append(to_db(dd21))
        s_dd11_db.append(to_db(dd11))
        s_cc21_db.append(to_db(cc21))
        s_cd21_db.append(to_db(cd21))
        cmrr_db.append(to_db(dd21) - to_db(cd21))

    # Insertion-loss deviation (RMS residual vs quadratic trend).
    poly = np.polyval(np.polyfit(freqs_ghz, np.asarray(s_dd21_db), 2), freqs_ghz)
    ild_rms_db = float(np.sqrt(np.mean((np.asarray(s_dd21_db) - poly) ** 2)))

    passive = max_sv <= 1.0 + 1.0e-9
    reciprocal = max_recip <= 1.0e-9
    unitary_ok = max_unitary_err < 1.0e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Exact_Unitary_4Port_MixedMode_Transform_over_MTL_expm",
        material_basis="image_method_microstrip_rlgc",
        validity_bounds=(
            f"max_unitary_sv_err={max_unitary_err:.3e}, max_sv={max_sv:.12f}",
            f"max_recip={max_recip:.3e}, skew_ps={spec.skew_ps:.2f}",
        ),
        failure_conditions=(
            "Cross-section uses image-method RLGC approximation without solder mask or vias",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(passive and reciprocal and unitary_ok),
        "max_unitary_sv_err": max_unitary_err,
        "max_sv": max_sv,
        "transform_confidence": "verified" if unitary_ok else "screen_only",
    }

    return {
        "freqs_ghz": [float(f) for f in freqs_ghz],
        "s_dd21_db": s_dd21_db,
        "s_dd11_db": s_dd11_db,
        "s_cc21_db": s_cc21_db,
        "s_cd21_db": s_cd21_db,
        "cmrr_db": cmrr_db,
        "max_s_cd21_lin": max_scd21_lin,
        "max_s_cd21_db": float(max(s_cd21_db)),
        "min_cmrr_db": float(min(cmrr_db)),
        "s_dd21_max_ghz_db": float(s_dd21_db[-1]),
        "ild_rms_db": ild_rms_db,
        "max_unitary_sv_err": max_unitary_err,
        "max_singular_value": max_sv,
        "max_reciprocity_error": max_recip,
        "passive": passive,
        "reciprocal": reciprocal,
        "transform_confidence": "verified" if unitary_ok else "screen_only",
        "confidence_level": "screen_only",
        "provenance": prov,
    }
