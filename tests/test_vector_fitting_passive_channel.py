"""Unit tests for normalized Levi rational channel transfer-function fit."""

from __future__ import annotations

import pytest

from eprjphys.solvers.vector_fitting_passive_channel import (
    RationalChannelFitSpec,
    fit_rational_channel_response,
)


def test_rational_channel_fit_stability_and_accuracy() -> None:
    res = fit_rational_channel_response(RationalChannelFitSpec(order=4))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["stable"] is True
    assert res["max_re_pole"] < 0.0
    assert res["rms_err"] < 1e-2
    assert res["dc_err"] < 1e-2
    assert res["provenance"]["conservation"]["passed"] is True


def test_rational_channel_fit_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        fit_rational_channel_response(RationalChannelFitSpec(order=1))
