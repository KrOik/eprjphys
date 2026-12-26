"""Reference Nusselt numbers and solver length conventions for PCB surfaces."""

import math

import numpy as np
import pytest

from eprjphys.solvers.thermal_25d import (
    ThermalLayerSpec,
    ThermalMaterialProps,
    pcb_forced_convection_h,
    pcb_natural_convection_h,
    solve_thermal_25d,
)


def test_isothermal_plate_reference_values() -> None:
    # Jaffer (2023) summary equations and Eq. (2), 300 K, Pr=0.707.
    # Ra based on A/P or height = 1e6, based on half the square side = 8e6.
    length = (1e6 * 300 * (15.89e-6) ** 2 / (9.80665 * 20 * 0.707)) ** (1 / 3)
    for face, scale, expected in (
        ("horizontal_up", 1, 18.85035209),
        ("horizontal_down", 2, 11.07242424),
        ("vertical", 1, 16.55004103),
    ):
        h = pcb_natural_convection_h(20, length, face, ambient_temp_c=16.85)
        assert h * scale * length / 0.0263 == pytest.approx(expected)
    cold = pcb_natural_convection_h(-20, length, "horizontal_up", ambient_temp_c=36.85)
    assert cold * 2 * length / 0.0263 == pytest.approx(11.07242424)
    # 4:1 rectangle: half the short side is 1.25 times A/P.
    h_rect = pcb_natural_convection_h(
        20, length, "horizontal_down", ambient_temp_c=16.85, half_short_side_m=1.25 * length
    )
    assert h_rect * 1.25 * length / 0.0263 == pytest.approx(8.43536474)


def test_small_plate_zero_rise_limit() -> None:
    h = pcb_natural_convection_h(np.array([0, 1e-6]), 0.001, ambient_temp_c=26.85)
    assert h[0] * 0.001 / 0.0263 == pytest.approx(2 / math.pi * (1 - 1 / math.sqrt(8)))
    assert h[1] > h[0]


def test_forced_only_plate_regimes() -> None:
    for re, factor in ((0, 0), (1e4, 66.4), (1e6, 0.037 * 1e6**0.8 - 871)):
        h = pcb_forced_convection_h(re * 15.89e-6, 1, ambient_temp_c=26.85)
        assert h / 0.0263 == pytest.approx(factor * 0.707 ** (1 / 3))
    for speed, length in ((-1, 1), (math.inf, 1), (1, 0), (200, 1)):
        with pytest.raises(ValueError):
            pcb_forced_convection_h(speed, length)


@pytest.mark.parametrize("length", [None, 0.08])
def test_solver_streamwise_length_and_still_air(length: float | None) -> None:
    def solve(speed: float | None):
        return solve_thermal_25d(
            [ThermalLayerSpec("top", 35e-6, 1.0)],
            np.arange(10.0),
            np.arange(4.0),
            1,
            1,
            materials=ThermalMaterialProps(
                small_board_convection=True,
                airflow_m_per_s=speed,
                airflow_side="top",
                use_temp_dependent_convection=speed is None,
                convection_char_length_m=length if speed is not None else None,
                include_radiation=False,
            ),
            joule_power_map_w=np.full((1, 4, 10), 1e-4),
        )

    result = solve(2)
    expected = pcb_forced_convection_h(2, length or 0.01)
    assert result.mean_h_conv_top_w_per_m2k == pytest.approx(expected)
    bottom = pcb_natural_convection_h(
        result.temperature_c[-1] - 25,
        0.01 * 0.004 / 0.028,
        "horizontal_down",
        half_short_side_m=0.002,
    )
    assert result.mean_h_conv_bottom_w_per_m2k == pytest.approx(bottom.mean(), rel=1e-3)
    np.testing.assert_allclose(solve(0).temperature_c, solve(None).temperature_c)


def test_natural_plate_uses_occupied_short_side() -> None:
    fraction = np.ones((6, 10))
    fraction[[0, -1]] = 0
    fraction[[1, -2]] = 0.5
    result = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        np.arange(10.0),
        np.arange(6.0),
        1,
        1,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            use_temp_dependent_convection=True,
            include_radiation=False,
        ),
        board_area_fraction=fraction,
        joule_power_map_w=fraction[None, :, :] * 1e-4,
    )
    expected = pcb_natural_convection_h(
        result.temperature_c[-1] - 25,
        0.01 * 0.003 / 0.026,
        "horizontal_down",
        half_short_side_m=0.0015,
    )
    assert result.mean_h_conv_bottom_w_per_m2k == pytest.approx(expected.mean(), rel=1e-3)
