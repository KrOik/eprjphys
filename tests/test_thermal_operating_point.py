"""End-to-end checks for the shipped demo, including independent rating flags."""

import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.server.thermal_study import thermal_trial
from eprjphys.solvers.mesh_25d import BoardDiscretization


def _run(ref="LDO1", family="SOT-23-5", **kwargs):
    board = load_board(demo_board_path())
    device = dict(refdes=ref, package_family=family)
    device.update(kwargs.pop("overrides", {}))
    if "output_current_a" not in device and "operating_current_a" not in device:
        device.setdefault("dissipation_w", 1.0)
    return thermal_trial(
        board,
        dict(dx_mm=0.5, devices=[device], **kwargs),
        lambda pitch: BoardDiscretization(board, pitch, max_grid_cells=1_000_000),
    )


def test_demo_mesh_history_and_independent_limits():
    # A deliberately hot, synthetic 2R fixture tests the independent limit
    # flags. The real demo package only publishes theta_JA.
    trial = _run(
        mesh_check=True,
        overrides=dict(
            theta_jb_c_per_w=42,
            theta_jc_c_per_w=70,
            tj_max_c=110,
        ),
    )
    assert trial["board_sink_heat_w"] == 0 < trial["edge_heat_w"]
    history = trial["mesh_history"]
    assert len(history) >= 3
    assert trial["mesh_reference_mm"] == history[-1]["dx_mm"] < 0.25
    assert trial["mesh_delta_c"] == history[-1]["step_delta_c"]
    assert trial["mesh_converged"] == all(
        h["step_delta_c"] <= trial["mesh_tolerance_c"] for h in history[-2:]
    )
    assert all(h["heat_balance_error_w"] < 1e-6 for h in history)
    row = trial["devices"][0]
    assert row["mesh_reference_temp_c"] == history[-1]["max_junction_temp_c"]
    assert row["tj_max_c"] < row["mesh_reference_temp_c"]
    for reason in ("0.6 W", "0.5 A", "超过设定温限"):
        assert any(reason in flag for flag in row["rating_violations"])
    assert trial["heat_balance_error_w"] < 1e-6


def test_demo_pad_only_and_thermal_source():
    result = _run(overrides=dict(pad_heat_only=True, dissipation_w=0.51))
    row = result["devices"][0]
    assert row["thermal_source"] == "pad_flux" and row["pad_heat_only"]
    assert row["junction_temp_c"] is row["margin_c"] is row["tj_max_c"] is None
    assert row["estimated_iout_a"] is None
    assert 0 < result["bottom_rayleigh"] < 1e6
    assert any("外推" in s for s in row["review_reasons"])
    assert row["heat_to_board_w"] == pytest.approx(0.51)
    assert result["ambient_heat_w"] == pytest.approx(0.51, abs=1e-6)
    with pytest.raises(ValueError, match="焊盘入板功率"):
        _run(overrides=dict(pad_heat_only=True, theta_jb_c_per_w=15))
    values = dict(theta_jb_c_per_w=25, theta_jc_c_per_w=70)
    missing = _run(overrides=values)["devices"][0]
    assert any("缺少标定" in r for r in missing["review_reasons"])
    given = _run(overrides=dict(values, thermal_model_source="  fixture A  "))["devices"][0]
    assert given["thermal_model_source"] == "fixture A"
    assert given["junction_temp_c"] == pytest.approx(missing["junction_temp_c"])


def test_demo_ldo_current_and_specified_connector():
    trial = _run(
        overrides=dict(output_current_a=0.5),
        connector_cooling=True,
        connector_conductance_w_per_k={"USB1": 0.01},
    )
    assert trial["board_sink_heat_w"] > 0
    assert trial["devices"][0]["power_w"] == pytest.approx((5 - 3.3) * 0.5 + 5 * 40e-6)
    assert trial["devices"][0]["power_source"] == "circuit_derived"
    assert trial["devices"][0]["user_manual_fields"] == []
    assert "0.5 A" in trial["devices"][0]["power_basis"]


def test_ldo_current_is_checked_even_on_pad_flux():
    row = _run(overrides=dict(operating_current_a=0.6, pad_heat_only=True))["devices"][0]
    assert row["estimated_iout_a"] is None
    assert row["operating_current_a"] == 0.6
    assert row["power_w"] == pytest.approx(1.0202)
    assert any("额定输出电流" in s for s in row["rating_violations"])


def test_demo_stm32_grade_limit_cannot_be_raised():
    trial = _run("U1", "LQFP-48", overrides=dict(dissipation_w=0.1, tj_max_c=200))
    row = trial["devices"][0]
    assert row["tj_max_c"] == 105
    assert row["junction_temp_c"] is row["margin_c"] is None
    assert trial["lowest_tj_margin_c"] is None and not row["derating_curve"]


@pytest.mark.parametrize("thickness_mm", [1.6, 0.1, 0.05])
def test_horizontal_rim_uses_physical_area_and_adjacent_air(thickness_mm):
    import numpy as np

    from eprjphys.solvers.thermal_25d import (
        CachedThermalModel,
        ThermalLayerSpec,
        ThermalMaterialProps,
        pcb_natural_convection_h,
    )

    x = np.arange(4) + 0.5
    edge = np.zeros((4, 4))
    edge[:, [0, -1]] += 0.001
    edge[[0, -1], :] += 0.001
    m = CachedThermalModel.from_specs(
        [ThermalLayerSpec("top", 18e-6, np.ones_like(edge), 0)],
        x,
        x,
        1.0,
        1.0,
        ambient_temp_c=25,
        materials=ThermalMaterialProps(
            use_temp_dependent_convection=True,
            small_board_convection=True,
            include_radiation=False,
            convection_char_length_m=0.001,
        ),
        default_board_thickness_mm=thickness_mm,
        edge_perimeter_m=edge,
    )
    r = m.solve_with_joule(
        joule_power_map_w=np.full((1, 4, 4), 1e-4), rad_tol_c=1e-7, rad_max_iter=80
    )
    dt = r.temperature_c[0] - 25
    r_sub = (thickness_mm / 1000.0) / 0.3
    dt_bot = dt / (1.0 + r.mean_h_conv_bottom_w_per_m2k * r_sub)
    for _ in range(4):
        h_bot = pcb_natural_convection_h(
            dt_bot, 0.001, "horizontal_down", ambient_temp_c=25, half_short_side_m=0.002
        )
        dt_bot = dt / (1.0 + h_bot * r_sub)
    h_top = pcb_natural_convection_h(
        dt, 0.001, "horizontal_up", ambient_temp_c=25, half_short_side_m=0.002
    )
    h = 0.5 * (h_top + h_bot)
    assert r.edge_heat_w == pytest.approx(np.sum(h * dt * edge) * thickness_mm / 1000, rel=1e-5)
