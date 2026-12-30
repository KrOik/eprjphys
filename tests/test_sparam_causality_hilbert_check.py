"""Unit tests for discrete S-parameter impulse causality & Parseval audit."""

from __future__ import annotations

import pytest

from eprjphys.solvers.sparam_causality_hilbert_check import (
    SparamCausalitySpec,
    audit_sparam_causality,
)


def test_sparam_causality_causal_vs_acausal() -> None:
    causal = audit_sparam_causality(SparamCausalitySpec(inject_acausal_advance_ps=0.0))
    assert causal["is_causal"] is True
    assert causal["acausal_energy_ratio"] < 1e-2
    assert causal["parseval_err_rel"] < 1e-12

    acausal = audit_sparam_causality(SparamCausalitySpec(inject_acausal_advance_ps=240.0))
    assert acausal["is_causal"] is False
    assert acausal["acausal_energy_ratio"] > 0.5
    assert acausal["parseval_err_rel"] < 1e-12


def test_sparam_causality_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="n_freq"):
        audit_sparam_causality(SparamCausalitySpec(n_freq=8))
