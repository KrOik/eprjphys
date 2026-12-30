"""Tests for MLCC piezoelectric acoustic singing & PCB modal coupling solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.piezo_mlcc_acoustic import (
    MlccAcousticSpec,
    a_weight_db,
    analyze_mlcc_acoustic_singing,
)


def test_c0g_silent_mirrored_quieter_and_aweight_1khz() -> None:
    assert abs(a_weight_db(1000.0)) < 1e-2
    c0g = analyze_mlcc_acoustic_singing(MlccAcousticSpec(dielectric="c0g_np0"))
    assert c0g["spl_dba"] == 0.0
    assert c0g["status"] == "silent"

    single = analyze_mlcc_acoustic_singing(MlccAcousticSpec(dielectric="x7r", mirrored_pair=False))
    mirr = analyze_mlcc_acoustic_singing(MlccAcousticSpec(dielectric="x7r", mirrored_pair=True))
    assert mirr["u_board_nm"] == pytest.approx(0.25 * single["u_board_nm"], rel=1e-12)
    assert mirr["spl_dba"] <= single["spl_dba"]


def test_acoustic_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_mlcc_acoustic_singing(MlccAcousticSpec(dielectric="bad"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        analyze_mlcc_acoustic_singing(MlccAcousticSpec(damping_ratio=0.0))
