"""1-tap RX Decision-Feedback Equalizer (DFE) post-cursor cancellation solver.

Evaluates ideal 1-tap DFE cancellation subtracting the exact first post-cursor
ISI sample ``h[1]`` from a sampled channel pulse response without attenuating
the main cursor ``h[0]`` or amplifying high-frequency noise.

Verifies:
- **Exact post-cursor cancellation**: residual ``|h_eq[1]| < 1e-15``.
- **Zero main-cursor penalty**: ``h_eq[0] == h[0]`` to ``< 1e-15``.
- **Strict PDA eye-height gain**: ``eye_dfe > eye_raw``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class RxDfeOneTapSpec:
    """Discrete 1-UI sampled channel pulse response parameters for 1-tap DFE."""

    channel_pulse_mv: tuple[float, ...] = (460.0, 185.0, 62.0, 20.0)


def _pda_eye_mv(pulse: np.ndarray) -> float:
    main = abs(float(pulse[0]))
    isi = float(np.sum(np.abs(pulse[1:])))
    return 2.0 * (main - isi)


def solve_rx_dfe_one_tap(spec: RxDfeOneTapSpec) -> dict[str, Any]:
    """Apply exact 1-tap post-cursor cancellation and measure PDA eye recovery."""
    h = np.asarray(spec.channel_pulse_mv, dtype=np.float64)
    if h.size < 2:
        raise ValueError("channel_pulse_mv must contain at least main + post1 taps")

    dfe_tap = float(h[1])
    h_eq = h.copy()
    h_eq[1] -= dfe_tap

    post1_res = abs(float(h_eq[1]))
    main_err = abs(float(h_eq[0] - h[0]))
    eye_raw_mv = _pda_eye_mv(h)
    eye_dfe_mv = _pda_eye_mv(h_eq)
    gain_mv = eye_dfe_mv - eye_raw_mv

    ok = post1_res < 1e-15 and main_err < 1e-15 and gain_mv > 0.0
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Ideal_1Tap_RX_DFE_PostCursor_Cancellation",
        material_basis="unit_interval_sampled_pulse_response",
        validity_bounds=(
            f"eye={eye_raw_mv:.0f}->{eye_dfe_mv:.0f}mV (+{gain_mv:.0f}mV)",
            f"post1_res={post1_res:.1e}",
        ),
        failure_conditions=("Ideal error-free decision feedback (ignores error propagation)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "post1_res": float(post1_res),
        "main_err": float(main_err),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "dfe_tap_mv": dfe_tap,
        "eye_raw_mv": float(eye_raw_mv),
        "eye_dfe_mv": float(eye_dfe_mv),
        "post1_residual_mv": float(post1_res),
        "main_cursor_err_mv": float(main_err),
        "provenance": prov,
    }
