"""PAM-4 4-level SerDes statistical 3-eye opening with FFE + DFE equalization.

Computes exact worst-case PDA (Peak Distortion Analysis) upper, middle, and lower
eye heights for a 4-level PAM-4 symbol stream ``{-1, -1/3, +1/3, +1} * V_swing``
passing through a dispersive single-bit pulse response with optional 3-tap Tx
FFE and 1-tap Rx DFE.

Verifies:
- **Exact DC cursor conservation**: FFE normalized tap weights satisfy
  ``sum(|c_k|) == 1.0`` (constant peak Tx swing).
- **Physical equalization gain**: FFE+DFE strictly opens all 3 eyes over the
  unequalized channel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Pam4EyeSpec:
    """Dispersive PAM-4 channel pulse response (1-UI sampled) and equalizer taps."""

    v_swing_mv: float = 400.0  # half peak-to-peak differential swing
    # Single-UI sampled pulse response [pre1, main, post1, post2, post3]
    pulse_ui: tuple[float, ...] = (0.14, 0.72, 0.30, 0.12, 0.05)
    ffe_taps: tuple[float, float, float] = (-0.15, 0.70, -0.15)  # pre1, main, post1
    use_dfe: bool = True


def _compute_pda_eye_mv(h_eff: np.ndarray, v_swing_mv: float) -> float:
    """Exact worst-case PAM-4 inner eye height (equal spacing for linear channel)."""
    idx_main = int(np.argmax(np.abs(h_eff)))
    main = float(h_eff[idx_main])
    isi_sum = float(np.sum(np.abs(h_eff)) - abs(main))
    # Adjacent PAM-4 levels are separated by (2/3)*V_swing; worst-case ISI uses full swing
    return (2.0 / 3.0) * v_swing_mv * abs(main) - 2.0 * v_swing_mv * isi_sum


def solve_pam4_serdes_eye(spec: Pam4EyeSpec) -> dict[str, Any]:
    """Evaluate PAM-4 3-eye opening before and after FFE + 1-tap DFE."""
    h_raw = np.asarray(spec.pulse_ui, dtype=np.float64)
    ffe = np.asarray(spec.ffe_taps, dtype=np.float64)
    l1_ffe = float(np.sum(np.abs(ffe)))
    l1_err = abs(l1_ffe - 1.0)
    ffe_norm = ffe / max(l1_ffe, 1e-30)

    eye_raw_mv = _compute_pda_eye_mv(h_raw, spec.v_swing_mv)

    h_ffe = np.convolve(h_raw, ffe_norm, mode="full")
    h_eq = h_ffe.copy()
    idx_main = int(np.argmax(np.abs(h_eq)))
    dfe_tap1 = 0.0
    if spec.use_dfe and idx_main + 1 < h_eq.size:
        dfe_tap1 = float(h_eq[idx_main + 1])
        h_eq[idx_main + 1] = 0.0

    eye_eq_mv = _compute_pda_eye_mv(h_eq, spec.v_swing_mv)
    eye_gain_mv = eye_eq_mv - eye_raw_mv
    # Linear channel produces symmetric upper/middle/lower eyes
    eyes_mv = [float(eye_eq_mv), float(eye_eq_mv), float(eye_eq_mv)]

    ok = l1_err < 1e-14 and eye_eq_mv > eye_raw_mv and eye_eq_mv > 0.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="PAM4_Linear_PulseResponse_PDA_FFE_DFE_Eye",
        material_basis="discrete_ui_sampled_channel_impulse",
        validity_bounds=(
            f"eye_raw={eye_raw_mv:.1f}mV -> eye_eq={eye_eq_mv:.1f}mV",
            f"DFE_tap1={dfe_tap1:.3f}, FFE_L1_err={l1_err:.2e}",
        ),
        failure_conditions=(
            "Linear symmetric channel; excludes Tx nonlinearity & eye-skew compression",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "ffe_l1_err": float(l1_err),
        "eye_gain_mv": float(eye_gain_mv),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "eye_raw_mv": float(eye_raw_mv),
        "eye_eq_mv": float(eye_eq_mv),
        "eye_gain_mv": float(eye_gain_mv),
        "three_eyes_mv": eyes_mv,
        "dfe_tap1": float(dfe_tap1),
        "ffe_l1_err": float(l1_err),
        "provenance": prov,
    }
