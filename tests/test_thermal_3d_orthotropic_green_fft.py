"""Unit tests for exact 2D FFT spectral anisotropic PCB thermal solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_orthotropic_green_fft import (
    SpectralThermal2DSpec,
    solve_thermal_2d_spectral_fft,
)


def test_spectral_thermal_fft_energy_and_residual() -> None:
    res = solve_thermal_2d_spectral_fft(SpectralThermal2DSpec())
    assert res["n_nodes"] == 4096
    assert res["energy_err_rel"] < 1e-13
    assert res["fd_res_rel"] < 1e-12
    assert res["t_max_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True

    zero = solve_thermal_2d_spectral_fft(SpectralThermal2DSpec(power_w=0.0))
    assert zero["t_max_c"] == 25.0 and zero["energy_err_rel"] == 0.0


def test_spectral_thermal_fft_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_2d_spectral_fft(SpectralThermal2DSpec(nx=4))
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_2d_spectral_fft(SpectralThermal2DSpec(h_conv_w_m2k=0.0))
