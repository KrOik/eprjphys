"""Tests for waveguide_coax_modes SIW solver (Wave 177)."""

import pytest

from eprjphys.solvers.waveguide_coax_modes import SiwWaveguideSpec, analyze_siw_waveguide


def test_dispersion_identity_and_cutoff() -> None:
    prop = analyze_siw_waveguide(SiwWaveguideSpec(freq_ghz=12.0))
    assert prop["confidence_level"] == "verified"
    assert prop["propagating"] is True
    assert prop["disp_id_rel"] < 1e-12
    assert prop["single_mode_bw_ghz"] > 4.0

    cut = analyze_siw_waveguide(SiwWaveguideSpec(freq_ghz=3.0))
    assert cut["propagating"] is False and cut["status"] == "cutoff"


def test_invalid_siw_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_siw_waveguide(SiwWaveguideSpec(via_pitch_mm=0.3, via_diam_mm=0.4))
