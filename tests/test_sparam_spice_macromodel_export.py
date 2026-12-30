"""Unit tests for Foster RC to SPICE .subckt macromodel round-trip exporter."""

from __future__ import annotations

import pytest

from eprjphys.solvers.sparam_spice_macromodel_export import (
    SpiceMacromodelSpec,
    export_foster_spice_macromodel,
)


def test_spice_macromodel_roundtrip_and_syntax() -> None:
    res = export_foster_spice_macromodel(SpiceMacromodelSpec(r_series_ohm=0.15))
    assert res["roundtrip_err_rel"] < 1e-11
    assert res["passive"] is True
    assert ".subckt EPRJPHYS_THERMAL_RC" in res["netlist"]
    assert ".ends EPRJPHYS_THERMAL_RC" in res["netlist"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_spice_macromodel_invalid() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        export_foster_spice_macromodel(SpiceMacromodelSpec(stages_r_c=()))
    with pytest.raises(ValueError, match="positive"):
        export_foster_spice_macromodel(SpiceMacromodelSpec(stages_r_c=((0.0, 1e-3),)))
