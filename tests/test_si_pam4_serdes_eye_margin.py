"""Tests for PAM-4 3-eye statistical pulse-response FFE+DFE solver."""

from __future__ import annotations

from eprjphys.solvers.si_pam4_serdes_eye_margin import (
    Pam4EyeSpec,
    solve_pam4_serdes_eye,
)


def test_pam4_serdes_eye_ffe_dfe_opens_eyes() -> None:
    res = solve_pam4_serdes_eye(Pam4EyeSpec())
    assert res["ffe_l1_err"] < 1e-14
    assert res["eye_eq_mv"] > res["eye_raw_mv"]
    assert res["eye_eq_mv"] > 0.0
    assert len(res["three_eyes_mv"]) == 3
    assert res["provenance"]["conservation"]["passed"] is True
