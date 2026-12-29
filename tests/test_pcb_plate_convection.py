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
    r_sub_1l = 1.6e-3 / 0.3
    dt_bot = (result.temperature_c[-1] - 25) / (
        1.0 + result.mean_h_conv_bottom_w_per_m2k * r_sub_1l
    )
    bottom = pcb_natural_convection_h(
        dt_bot,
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
    r_sub_1l = 1.6e-3 / 0.3
    dt_bot = (result.temperature_c[-1] - 25) / (
        1.0 + result.mean_h_conv_bottom_w_per_m2k * r_sub_1l
    )
    expected = pcb_natural_convection_h(
        dt_bot,
        0.01 * 0.003 / 0.026,
        "horizontal_down",
        half_short_side_m=0.0015,
    )
    weighted_expected = float(np.sum(expected * fraction) / np.sum(fraction))
    assert result.mean_h_conv_bottom_w_per_m2k == pytest.approx(weighted_expected, rel=1e-3)


def test_low_airflow_never_hotter_than_still_air() -> None:
    """Mixed-convection floor prevents very low forced airflow from being hotter than still air."""
    xs = np.arange(10.0) + 0.5
    ys = np.arange(10.0) + 0.5
    q = np.full((1, 10, 10), 2e-3)
    still = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            use_temp_dependent_convection=True,
            include_radiation=False,
        ),
        joule_power_map_w=q,
    )
    low_air = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            airflow_m_per_s=0.05,
            airflow_side="both",
            include_radiation=False,
        ),
        joule_power_map_w=q,
    )
    assert low_air.peak_temp_c <= still.peak_temp_c + 1e-6
    assert low_air.mean_h_conv_top_w_per_m2k >= still.mean_h_conv_top_w_per_m2k - 1e-6


def test_single_layer_bottom_convection_uses_bottom_surface_temp() -> None:
    """1-layer board evaluates bottom natural convection at t_bot_surf (cooler than top copper)."""
    xs = np.arange(6.0) + 0.5
    q = np.full((1, 6, 6), 0.02)
    res = solve_thermal_25d(
        [ThermalLayerSpec("top", 35e-6, 1.0)],
        xs,
        xs,
        1.0,
        1.0,
        default_board_thickness_mm=3.2,
        materials=ThermalMaterialProps(
            k_fr4_z_w_per_mk=0.15,
            small_board_convection=True,
            use_temp_dependent_convection=True,
            include_radiation=False,
        ),
        joule_power_map_w=q,
    )
    h_at_top_cu = pcb_natural_convection_h(
        res.temperature_c[-1] - 25.0,
        0.006 * 0.006 / 0.024,
        "horizontal_down",
        half_short_side_m=0.003,
    )
    assert res.mean_h_conv_bottom_w_per_m2k < float(np.mean(h_at_top_cu))
    assert abs(res.heat_balance_error_w) < 1e-8
