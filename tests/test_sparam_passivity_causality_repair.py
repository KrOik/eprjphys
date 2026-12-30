"""Unit tests for multi-port S-parameter passivity & reciprocity repair."""

from __future__ import annotations

import numpy as np
import pytest

from eprjphys.solvers.sparam_passivity_causality_repair import (
    SParamRepairSpec,
    repair_sparam_passivity_reciprocity,
)


def test_sparam_repair_enforces_passivity_and_reciprocity() -> None:
    rng = np.random.default_rng(42)
    n_f = 16
    s_bad = np.zeros((n_f, 2, 2), dtype=np.complex128)
    for k in range(n_f):
        s_bad[k] = np.array([[0.15, 1.05], [1.02, 0.14]]) * np.exp(-1j * 0.2 * k)
        s_bad[k] += 0.01 * (rng.standard_normal((2, 2)) + 1j * rng.standard_normal((2, 2)))

    res = repair_sparam_passivity_reciprocity(s_bad, SParamRepairSpec(passivity_margin=1e-5))
    assert res["passive_before"] is False
    assert res["passive_after"] is True
    assert res["max_sv_after"] <= 1.0 - 1e-5 + 1e-12
    assert res["max_recip_after"] < 1e-14
    assert res["repaired_points"] > 0
    assert res["provenance"]["conservation"]["passed"] is True


def test_sparam_repair_leaves_passive_reciprocal_untouched() -> None:
    s_good = np.zeros((10, 2, 2), dtype=np.complex128)
    for k in range(10):
        s_good[k] = np.array([[0.1, 0.7], [0.7, 0.1]]) * np.exp(-1j * 0.15 * k)
    res = repair_sparam_passivity_reciprocity(s_good)
    assert res["passive_before"] is True
    assert res["repaired_points"] == 0
    assert res["frob_distortion_rel"] == pytest.approx(0.0, abs=1e-15)


def test_sparam_repair_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        repair_sparam_passivity_reciprocity(np.zeros((4, 2, 3), dtype=np.complex128))
