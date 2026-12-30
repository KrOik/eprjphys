"""Unit tests for 2D Nedelec H(curl) edge-element waveguide FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.fem_2d_curl_waveguide_edge import (
    EdgeWaveguide2DSpec,
    solve_edge_waveguide_2d_curl,
)


def test_edge_waveguide_te_modes_and_null_separation() -> None:
    res = solve_edge_waveguide_2d_curl(EdgeWaveguide2DSpec())
    assert len(res["fc_num_ghz"]) == 3
    assert res["n_null_modes"] > 0
    assert res["max_err_pct"] < 1.5
    assert res["orth_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_edge_waveguide_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_edge_waveguide_2d_curl(EdgeWaveguide2DSpec(a_mm=0.0))
    with pytest.raises(ValueError, match="Grid"):
        solve_edge_waveguide_2d_curl(EdgeWaveguide2DSpec(nx=2))
