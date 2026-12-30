"""Unit tests for 3D Whitney H(curl) tetrahedral edge-element cavity FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_3d_tet_edge_cavity import (
    Tet3DEdgeCavitySpec,
    solve_em_3d_tet_edge_cavity,
)


def test_tet3d_edge_cavity_te101_and_null_separation() -> None:
    res = solve_em_3d_tet_edge_cavity(Tet3DEdgeCavitySpec())
    assert res["n_null_modes"] > 0
    assert res["err_pct"] < 3.0
    assert res["orth_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_tet3d_edge_cavity_invalid() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_em_3d_tet_edge_cavity(Tet3DEdgeCavitySpec(a_mm=0.0))
    with pytest.raises(ValueError, match=">= 2"):
        solve_em_3d_tet_edge_cavity(Tet3DEdgeCavitySpec(nx=1))
