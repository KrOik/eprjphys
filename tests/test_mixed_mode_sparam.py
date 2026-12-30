"""Tests for mixed-mode 4-port differential S-parameter, skew & CMRR analyzer."""

from __future__ import annotations

import cmath
import math

import numpy as np
import pytest

from eprjphys.solvers.mixed_mode_sparam import (
    DiffPairMixedModeSpec,
    analyze_diff_pair_mixed_mode,
    se4_to_mixed_mode,
)


def test_unitary_transform_and_analytical_skew_conversion() -> None:
    f_hz = 5.0e9
    skew_s = 25.0e-12
    phi = 2.0 * math.pi * f_hz * skew_s
    p_del = cmath.exp(-1j * phi)
    # Uncoupled lossless 4-port [1p,1n,2p,2n] with delay phi on leg n.
    s_se = np.array(
        [
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, p_del],
            [1.0, 0.0, 0.0, 0.0],
            [0.0, p_del, 0.0, 0.0],
        ],
        dtype=np.complex128,
    )
    s_mm = se4_to_mixed_mode(s_se)
    sv_se = np.linalg.svd(s_se, compute_uv=False)
    sv_mm = np.linalg.svd(s_mm, compute_uv=False)
    assert np.allclose(sv_se, sv_mm, atol=1e-12)
    assert math.isclose(abs(s_mm[1, 0]), abs(math.cos(0.5 * phi)), abs_tol=1e-12)
    assert math.isclose(abs(s_mm[3, 0]), abs(math.sin(0.5 * phi)), abs_tol=1e-12)


def test_diff_pair_zero_skew_and_skew_scaling() -> None:
    r0 = analyze_diff_pair_mixed_mode(DiffPairMixedModeSpec(skew_ps=0.0, n_freqs=20))
    r5 = analyze_diff_pair_mixed_mode(DiffPairMixedModeSpec(skew_ps=5.0, n_freqs=20))
    r15 = analyze_diff_pair_mixed_mode(DiffPairMixedModeSpec(skew_ps=15.0, n_freqs=20))

    for res in (r0, r5, r15):
        assert res["passive"] is True and res["reciprocal"] is True
        assert res["transform_confidence"] == "verified"
        assert res["max_unitary_sv_err"] < 1e-12

    assert r0["max_s_cd21_lin"] < 1e-12
    assert r15["max_s_cd21_db"] > r5["max_s_cd21_db"] > r0["max_s_cd21_db"]
    assert r15["min_cmrr_db"] < r5["min_cmrr_db"] < r0["min_cmrr_db"]

    with pytest.raises(ValueError):
        se4_to_mixed_mode(np.eye(2))
