"""Thermal 2R junction closed-form, radiation conservation, convection, Kohlrausch path
heating, solver reuse, and feedback invariants."""

from __future__ import annotations

import math

import numpy as np
import pytest
import shapely as sh

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import oz_to_m
from eprjphys.orchestration import thermal_feedback
from eprjphys.solvers import (
    IPC2152_TEST_BOARD_PROPS,
    IPC2152_TEST_BOARD_THICKNESS_MM,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ViaCurrentResult,
    copper_resistivity,
    device_intents_to_heat_sources,
    ipc2152_natural_convection_h,
    solve_dc_ir_from_board,
    solve_thermal_25d,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.path_heating import _K_W_MK, _RHO_OHM_M, local_heating
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ThermalViaSpec,
    extract_device_heat_sources_from_board,
    pcb_forced_convection_h,
    pcb_natural_convection_h,
    solve_coupled_electro_thermal_from_board,
)
from helpers.board_builders import _make_board_with_ic_footprints

pytestmark = pytest.mark.analytical


# ===========================================================================
# Source: test_thermal_2r_junction.py
# ===========================================================================


def _uniform_grid(
    width_mm: float = 20.0,
    height_mm: float = 20.0,
    dx_mm: float = 1.0,
    dy_mm: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    nx = int(round(width_mm / dx_mm))
    ny = int(round(height_mm / dy_mm))
    x = np.arange(nx, dtype=np.float64) * dx_mm + 0.5 * dx_mm
    y = np.arange(ny, dtype=np.float64) * dy_mm + 0.5 * dy_mm
    return x, y


def test_2r_exact_analytical_closed_form_with_heatsink() -> None:
    """Isothermal 1L board + 2R junction with heatsink matches exact 2-node circuit (<0.01%)."""
    width_mm, height_mm = 20.0, 20.0
    x, y = _uniform_grid(width_mm, height_mm, dx_mm=2.0, dy_mm=2.0)
    area_m2 = (width_mm * 1.0e-3) * (height_mm * 1.0e-3)
    t_board_mm = 1.6
    t_board_m = t_board_mm * 1.0e-3

    h_top = 12.0
    h_bot = 8.0
    k_z = 0.3
    mats = ThermalMaterialProps(
        k_cu_w_per_mk=385.0,
        k_fr4_xy_w_per_mk=0.8,
        k_fr4_z_w_per_mk=k_z,
        h_conv_top_w_per_m2k=h_top,
        h_conv_bottom_w_per_m2k=h_bot,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )

    p_w = 4.0
    theta_jb = 15.0
    theta_jc = 4.0
    r_hs = 10.0
    t_amb = 25.0

    # Couple uniformly across the entire board so the board is strictly isothermal.
    full_region = (0.5 * width_mm, 0.5 * height_mm, width_mm, height_mm)
    hs = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=full_region,
        power_w=p_w,
        theta_jb_c_per_w=theta_jb,
        theta_jc_c_per_w=theta_jc,
        heatsink_rth_c_per_w=r_hs,
        tj_max_c=125.0,
    )
    res = solve_thermal_25d(
        layers=[ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0)],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=2.0,
        dy_mm=2.0,
        heat_sources=[hs],
        ambient_temp_c=t_amb,
        materials=mats,
        default_board_thickness_mm=t_board_mm,
    )

    # Exact 2-node analytical solution:
    g_top_surf = h_top * area_m2
    r_sub = t_board_m / (k_z * area_m2)
    g_bot_surf = 1.0 / (r_sub + 1.0 / (h_bot * area_m2))
    g_board_amb = g_top_surf + g_bot_surf

    g_jb = 1.0 / theta_jb
    g_top_junc = 1.0 / (theta_jc + r_hs)
    g_board_branch = 1.0 / (theta_jb + 1.0 / g_board_amb)

    dt_j_exact = p_w / (g_top_junc + g_board_branch)
    dt_b_exact = dt_j_exact * g_jb / (g_jb + g_board_amb)
    q_board_exact = g_jb * (dt_j_exact - dt_b_exact)
    q_top_exact = g_top_junc * dt_j_exact

    assert len(res.device_results) == 1
    dev = res.device_results[0]
    assert dev.refdes == "U1"
    assert dev.model_kind == "2r"
    assert dev.junction_temp_c == pytest.approx(t_amb + dt_j_exact, rel=1e-4)
    assert dev.board_temp_c == pytest.approx(t_amb + dt_b_exact, rel=1e-4)
    assert dev.heat_to_board_w == pytest.approx(q_board_exact, rel=1e-4)
    assert dev.heat_to_top_w == pytest.approx(q_top_exact, rel=1e-4)
    assert dev.heat_to_board_w + dev.heat_to_top_w == pytest.approx(p_w, abs=1e-9)
    assert dev.heat_to_board_ratio == pytest.approx(q_board_exact / p_w, rel=1e-4)
    assert dev.margin_c == pytest.approx(125.0 - dev.junction_temp_c, abs=1e-9)
    assert dev.over_temp is (dev.junction_temp_c > 125.0)


def test_2r_exact_analytical_closed_form_natural_convection_top() -> None:
    """Isothermal 1-layer board + 2R junction with natural convection top matches closed form."""
    width_mm, height_mm = 20.0, 20.0
    x, y = _uniform_grid(width_mm, height_mm, dx_mm=2.0, dy_mm=2.0)
    area_m2 = (width_mm * 1.0e-3) * (height_mm * 1.0e-3)
    t_board_mm = 1.6
    t_board_m = t_board_mm * 1.0e-3

    h_top = 10.0
    h_bot = 8.0
    k_z = 0.3
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=h_top,
        h_conv_bottom_w_per_m2k=h_bot,
        k_fr4_z_w_per_mk=k_z,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )

    p_w = 2.0
    theta_jb = 20.0
    theta_jc = 12.0
    body_area_mm2 = 25.0  # 5mm x 5mm package
    t_amb = 25.0

    hs = HeatSourceSpec(
        name="U2",
        layer="TopLayer",
        region=(0.5 * width_mm, 0.5 * height_mm, width_mm, height_mm),
        power_w=p_w,
        theta_jb_c_per_w=theta_jb,
        theta_jc_c_per_w=theta_jc,
        body_area_mm2=body_area_mm2,
    )
    res = solve_thermal_25d(
        layers=[ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=1.0)],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=2.0,
        dy_mm=2.0,
        heat_sources=[hs],
        ambient_temp_c=t_amb,
        materials=mats,
        default_board_thickness_mm=t_board_mm,
    )

    g_top_surf = h_top * area_m2
    g_bot_surf = 1.0 / (t_board_m / (k_z * area_m2) + 1.0 / (h_bot * area_m2))
    g_board_amb = g_top_surf + g_bot_surf

    r_top_amb = 1.0 / ((body_area_mm2 * 1.0e-6) * h_top)
    g_top_junc = 1.0 / (theta_jc + r_top_amb)
    g_jb = 1.0 / theta_jb
    g_board_branch = 1.0 / (theta_jb + 1.0 / g_board_amb)

    dt_j_exact = p_w / (g_top_junc + g_board_branch)
    dt_b_exact = dt_j_exact * g_jb / (g_jb + g_board_amb)

    dev = res.device_results[0]
    assert dev.junction_temp_c == pytest.approx(t_amb + dt_j_exact, rel=1e-4)
    assert dev.board_temp_c == pytest.approx(t_amb + dt_b_exact, rel=1e-4)
    assert dev.heat_to_board_w + dev.heat_to_top_w == pytest.approx(p_w, abs=1e-9)
    # Without heatsink on a small 5x5mm package, most heat (>90%) flows into the PCB.
    assert dev.heat_to_board_ratio > 0.90


def test_2r_energy_conservation_with_radiation_and_mixed_devices() -> None:
    """Every 2R device satisfies Q_board + Q_top == P_w to machine precision with radiation."""
    x, y = _uniform_grid(40.0, 40.0, dx_mm=1.0, dy_mm=1.0)
    mats = ThermalMaterialProps(include_radiation=True, use_temp_dependent_convection=True)

    sources = [
        HeatSourceSpec(
            name="U2",
            layer="TopLayer",
            region=(28.0, 20.0, 6.0, 6.0),
            power_w=3.0,
            theta_jb_c_per_w=12.0,
            theta_jc_c_per_w=5.0,
            heatsink_rth_c_per_w=25.0,
            tj_max_c=150.0,
        ),
        HeatSourceSpec(
            name="U1",
            layer="TopLayer",
            region=(10.0, 20.0, 4.0, 4.0),
            power_w=1.5,
            theta_jb_c_per_w=18.0,
            theta_jc_c_per_w=15.0,
            body_area_mm2=16.0,
            tj_max_c=125.0,
        ),
        HeatSourceSpec(
            name="R1",
            layer="TopLayer",
            region=(20.0, 6.0, 3.0, 2.0),
            power_w=0.5,
        ),
    ]
    joule_map = np.zeros((2, len(y), len(x)), dtype=np.float64)
    joule_map[0, 10:15, 10:15] = 0.01  # 0.25 W Joule heating

    res = solve_thermal_25d(
        layers=[
            ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5),
            ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.8),
        ],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        joule_power_map_w=joule_map,
        heat_sources=sources,
        ambient_temp_c=25.0,
        materials=mats,
    )

    assert [d.refdes for d in res.device_results] == ["R1", "U1", "U2"]
    assert res.total_power_w == pytest.approx(3.0 + 1.5 + 0.5 + 0.25, abs=1e-9)

    by_ref = {d.refdes: d for d in res.device_results}
    for ref in ("U1", "U2"):
        d = by_ref[ref]
        assert d.model_kind == "2r"
        assert d.junction_temp_c > d.board_temp_c
        assert d.heat_to_board_w + d.heat_to_top_w == pytest.approx(d.power_w, abs=1e-9)
        assert 0.0 < d.heat_to_board_ratio < 1.0

    r1 = by_ref["R1"]
    assert r1.model_kind == "surface"
    assert r1.board_temp_c > 25.0
    assert r1.junction_temp_c is r1.margin_c is None
    assert r1.heat_to_board_w == pytest.approx(0.5, abs=1e-12)
    assert r1.heat_to_top_w == pytest.approx(0.0, abs=1e-12)
    assert r1.heat_to_board_ratio == pytest.approx(1.0, abs=1e-12)

    # Board power map sums to joule + surface + sum(2R heat_to_board_w)
    expected_board_in = 0.25 + 0.5 + by_ref["U1"].heat_to_board_w + by_ref["U2"].heat_to_board_w
    assert float(np.sum(res.power_map_w)) == pytest.approx(expected_board_in, abs=1e-8)


def test_2r_heatsink_and_thermal_vias_heat_split_trends() -> None:
    """Heatsink lowers T_j & board heat ratio; thermal vias lower T_j & raise board heat ratio."""
    x, y = _uniform_grid(30.0, 30.0, dx_mm=1.0, dy_mm=1.0)
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.4),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.9),
    ]
    mats = ThermalMaterialProps(include_radiation=True)

    base_hs = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(15.0, 15.0, 5.0, 5.0),
        epad_region=(15.0, 15.0, 3.0, 3.0),
        power_w=3.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=4.0,
        body_area_mm2=25.0,
        tj_max_c=125.0,
    )
    res_base = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[base_hs],
        materials=mats,
    )

    # Case B: add a top heatsink (Rth = 8 C/W)
    hs_with_sink = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(15.0, 15.0, 5.0, 5.0),
        epad_region=(15.0, 15.0, 3.0, 3.0),
        power_w=3.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=4.0,
        heatsink_rth_c_per_w=8.0,
        body_area_mm2=25.0,
        tj_max_c=125.0,
    )
    res_sink = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[hs_with_sink],
        materials=mats,
    )

    # Case C: add 3x3 thermal via array under EPAD (with heatsink so split shifts clearly)
    vias = [
        ThermalViaSpec(
            x_mm=14.0 + i,
            y_mm=14.0 + j,
            drill_mm=0.3,
            start_layer="TopLayer",
            end_layer="BottomLayer",
            count=1,
        )
        for i in range(3)
        for j in range(3)
    ]
    res_sink_vias = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[hs_with_sink],
        thermal_vias=vias,
        materials=mats,
    )

    d_base = res_base.device_results[0]
    d_sink = res_sink.device_results[0]
    d_vias = res_sink_vias.device_results[0]

    # Adding heatsink cools both junction and board, and diverts heat out the top.
    assert d_sink.junction_temp_c < d_base.junction_temp_c - 10.0
    assert d_sink.board_temp_c < d_base.board_temp_c
    assert d_sink.heat_to_board_ratio < d_base.heat_to_board_ratio - 0.25

    # Adding thermal vias under EPAD cools junction & board further, and pulls MORE heat into board.
    assert d_vias.junction_temp_c < d_sink.junction_temp_c
    assert d_vias.board_temp_c < d_sink.board_temp_c
    assert d_vias.heat_to_board_ratio > d_sink.heat_to_board_ratio


def test_2r_epad_localization_concentrates_board_heat_flux() -> None:
    """Coupling G_jb into the smaller EPAD produces higher local board peak than full-body smear."""
    x, y = _uniform_grid(24.0, 24.0, dx_mm=0.5, dy_mm=0.5)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.2)]
    mats = ThermalMaterialProps(include_radiation=False)

    hs_full = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(12.0, 12.0, 6.0, 6.0),
        power_w=2.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=15.0,
        body_area_mm2=36.0,
    )
    hs_epad = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(12.0, 12.0, 6.0, 6.0),
        epad_region=(12.0, 12.0, 2.0, 2.0),
        power_w=2.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=15.0,
        body_area_mm2=36.0,
    )

    res_full = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=0.5,
        dy_mm=0.5,
        heat_sources=[hs_full],
        materials=mats,
    )
    res_epad = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=0.5,
        dy_mm=0.5,
        heat_sources=[hs_epad],
        materials=mats,
    )

    assert res_epad.peak_temp_c > res_full.peak_temp_c + 5.0
    assert res_epad.device_results[0].junction_temp_c > res_full.device_results[0].junction_temp_c
    assert res_epad.device_results[0].board_temp_c > res_full.device_results[0].board_temp_c


def test_over_temp_flag_and_surface_theta_ja_fallback() -> None:
    """Verify over_temp / margin_c and surface theta_ja fallback."""
    x, y = _uniform_grid(20.0, 20.0, dx_mm=1.0, dy_mm=1.0)
    layers = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.3)]

    hs_hot = HeatSourceSpec(
        name="U_HOT",
        layer="TopLayer",
        region=(10.0, 10.0, 4.0, 4.0),
        power_w=5.0,
        theta_jb_c_per_w=25.0,
        theta_jc_c_per_w=30.0,
        tj_max_c=125.0,
    )
    hs_surf = HeatSourceSpec(
        name="U_SURF",
        layer="TopLayer",
        region=(4.0, 4.0, 3.0, 3.0),
        power_w=0.5,
        theta_ja_c_per_w=60.0,
        tj_max_c=125.0,
    )
    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[hs_hot, hs_surf],
        ambient_temp_c=25.0,
    )
    by_ref = {d.refdes: d for d in res.device_results}
    assert by_ref["U_HOT"].over_temp is True
    assert by_ref["U_HOT"].margin_c is not None and by_ref["U_HOT"].margin_c < 0.0

    assert by_ref["U_SURF"].model_kind == "surface"
    # Reference theta_JA alone cannot identify a junction-to-board temperature rise.
    surface = by_ref["U_SURF"]
    assert surface.board_temp_c > 125.0
    assert surface.junction_temp_c is surface.margin_c is None
    assert not surface.over_temp  # A board crossing is not a calculated junction crossing.


def test_per_layer_thermal_k_lowers_temperature_on_mcpcb() -> None:
    """High-k dielectric/aluminum substrate strictly lowers board and junction temperature."""
    x, y = _uniform_grid(30.0, 30.0, dx_mm=1.0, dy_mm=1.0)
    hs = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(15.0, 15.0, 4.0, 4.0),
        power_w=3.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=15.0,
    )
    res_fr4 = solve_thermal_25d(
        layers=[
            ThermalLayerSpec(
                name="TopLayer",
                copper_thickness_m=35e-6,
                copper_fill=0.3,
                k_diel_xy_w_per_mk=0.8,
                k_diel_z_w_per_mk=0.3,
            )
        ],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[hs],
    )
    res_mcpcb = solve_thermal_25d(
        layers=[
            ThermalLayerSpec(
                name="TopLayer",
                copper_thickness_m=35e-6,
                copper_fill=0.3,
                k_diel_xy_w_per_mk=120.0,
                k_diel_z_w_per_mk=14.0,
            )
        ],
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[hs],
    )
    assert res_mcpcb.peak_temp_c < res_fr4.peak_temp_c - 15.0
    assert (
        res_mcpcb.device_results[0].junction_temp_c
        < res_fr4.device_results[0].junction_temp_c - 15.0
    )


def _make_qfn_board(*, alu_mcpcb: bool = False) -> BoardGeometry:
    if alu_mcpcb:
        stackup = [
            StackupLayer(
                name="TopLayer",
                index=0,
                kind="copper",
                thickness_m=35e-6,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
            StackupLayer(
                name="ThermalDiel",
                index=1,
                kind="dielectric",
                thickness_m=0.10e-3,
                thermal_k_xy_w_per_mk=1.0,
                thermal_k_z_w_per_mk=1.0,
            ),
            StackupLayer(
                name="AluminumBase",
                index=2,
                kind="dielectric",
                thickness_m=1.465e-3,
                thermal_k_xy_w_per_mk=130.0,
                thermal_k_z_w_per_mk=130.0,
            ),
        ]
    else:
        stackup = [
            StackupLayer(
                name="TopLayer",
                index=0,
                kind="copper",
                thickness_m=35e-6,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
            StackupLayer(
                name="Core1",
                index=1,
                kind="dielectric",
                thickness_m=1.53e-3,
                thermal_k_xy_w_per_mk=0.8,
                thermal_k_z_w_per_mk=0.3,
            ),
            StackupLayer(
                name="BottomLayer",
                index=2,
                kind="copper",
                thickness_m=35e-6,
                thermal_k_xy_w_per_mk=385.0,
                thermal_k_z_w_per_mk=385.0,
            ),
        ]

    # QFN-16 4x4mm with 16 small perimeter pads + 1 large 2.6x2.6mm center EPAD at (15, 10)
    pads: list[Pad] = [
        Pad(
            refdes="J1",
            pin="1",
            net="3V3",
            layer="TopLayer",
            x_mm=3.0,
            y_mm=10.0,
            width_mm=2.0,
            height_mm=2.0,
        ),
    ]
    cx, cy = 15.0, 10.0
    for idx in range(4):
        offset = -1.2 + idx * 0.8
        pads.append(
            Pad(
                refdes="U1",
                pin=str(idx + 1),
                net="3V3" if idx == 0 else "SIG",
                layer="TopLayer",
                x_mm=cx - 2.0,
                y_mm=cy + offset,
                width_mm=0.6,
                height_mm=0.3,
            )
        )
        pads.append(
            Pad(
                refdes="U1",
                pin=str(idx + 5),
                net="SIG",
                layer="TopLayer",
                x_mm=cx + offset,
                y_mm=cy - 2.0,
                width_mm=0.3,
                height_mm=0.6,
            )
        )
        pads.append(
            Pad(
                refdes="U1",
                pin=str(idx + 9),
                net="SIG",
                layer="TopLayer",
                x_mm=cx + 2.0,
                y_mm=cy + offset,
                width_mm=0.6,
                height_mm=0.3,
            )
        )
        pads.append(
            Pad(
                refdes="U1",
                pin=str(idx + 13),
                net="SIG",
                layer="TopLayer",
                x_mm=cx + offset,
                y_mm=cy + 2.0,
                width_mm=0.3,
                height_mm=0.6,
            )
        )
    # Center exposed thermal pad (EPAD)
    pads.append(
        Pad(
            refdes="U1",
            pin="17",
            net="GND",
            layer="TopLayer",
            x_mm=cx,
            y_mm=cy,
            width_mm=2.6,
            height_mm=2.6,
        )
    )

    polys = [
        CopperPolygon(
            net="3V3",
            layer="TopLayer",
            exterior_mm=((1.0, 8.0), (14.5, 8.0), (14.5, 12.0), (1.0, 12.0)),
        ),
    ]
    if not alu_mcpcb:
        polys.append(
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((1.0, 1.0), (23.0, 1.0), (23.0, 19.0), (1.0, 19.0)),
            )
        )
    traces = [
        TraceSegment(
            net="3V3",
            layer="TopLayer",
            start_mm=(3.0, 10.0),
            end_mm=(13.0, 8.8),
            width_mm=1.0,
        ),
    ]
    vias = (
        []
        if alu_mcpcb
        else [
            Via(
                net="GND",
                x_mm=15.0,
                y_mm=10.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
        ]
    )

    return BoardGeometry(
        name="qfn_test",
        stackup=stackup,
        nets={"3V3": NetInfo("3V3", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        polygons=polys,
        traces=traces,
        vias=vias,
        pads=pads,
        components=[
            Component(
                refdes="J1",
                component_id="c1",
                layer="TopLayer",
                x_mm=3.0,
                y_mm=10.0,
                footprint="Header_1x02",
            ),
            Component(
                refdes="U1",
                component_id="c2",
                layer="TopLayer",
                x_mm=cx,
                y_mm=cy,
                footprint="QFN-16_4x4mm_EP",
            ),
        ],
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (24.0, 0.0), (24.0, 20.0), (0.0, 20.0))),
    )


def test_extract_device_heat_sources_auto_matches_template_and_epad() -> None:
    """Auto-matches QFN-4x4-EP from Component.footprint and detects center EPAD from board.pads."""
    board = _make_qfn_board(alu_mcpcb=False)

    # Without intent, device_powers alone triggers footprint template + EPAD detection.
    sources = extract_device_heat_sources_from_board(board, device_powers={"U1": 2.0})
    assert len(sources) == 1
    hs = sources[0]
    assert hs.name == "U1"
    assert hs.theta_jb_c_per_w is not None and hs.theta_jb_c_per_w > 0.0
    assert hs.theta_jc_c_per_w is not None and hs.theta_jc_c_per_w > 0.0
    assert hs.tj_max_c is not None and hs.tj_max_c >= 125.0
    assert hs.epad_region == pytest.approx((15.0, 10.0, 2.6, 2.6))

    # Explicit DevicePowerIntent overrides template values.
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=2.5,
                package_family="QFN-4x4-EP",
                theta_jb_c_per_w=7.5,
                heatsink_rth_c_per_w=12.0,
                tj_max_c=150.0,
                confirmed=True,
            )
        ]
    )
    sources_override = extract_device_heat_sources_from_board(board, intent=intent)
    hs2 = sources_override[0]
    assert hs2.power_w == pytest.approx(2.5)
    assert hs2.theta_jb_c_per_w == pytest.approx(7.5)
    assert hs2.heatsink_rth_c_per_w == pytest.approx(12.0)
    assert hs2.tj_max_c == pytest.approx(150.0)
    assert hs2.epad_region == pytest.approx((15.0, 10.0, 2.6, 2.6))


def test_coupled_from_board_2r_cache_parity_and_stackup_k() -> None:
    """Coupled board solve matches cached vs uncached and honors Aluminum MCPCB stackup k."""
    board_fr4 = _make_qfn_board(alu_mcpcb=False)
    board_alu = _make_qfn_board(alu_mcpcb=True)

    board_bounds = (0.0, 0.0, 24.0, 20.0)
    res_cached = solve_coupled_electro_thermal_from_board(
        board_fr4,
        net="3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        total_current_a=0.5,
        device_powers={"U1": 0.8},
        dx_mm=1.0,
        dy_mm=1.0,
        bounds_mm=board_bounds,
        use_cache=True,
    )
    res_uncached = solve_coupled_electro_thermal_from_board(
        board_fr4,
        net="3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        total_current_a=0.5,
        device_powers={"U1": 0.8},
        dx_mm=1.0,
        dy_mm=1.0,
        bounds_mm=board_bounds,
        use_cache=False,
    )

    assert res_cached.converged and res_uncached.converged
    assert len(res_cached.thermal_result.device_results) == 1
    d_c = res_cached.thermal_result.device_results[0]
    d_u = res_uncached.thermal_result.device_results[0]
    assert d_c.model_kind == "2r"
    assert d_c.junction_temp_c == pytest.approx(d_u.junction_temp_c, rel=1e-4)
    assert d_c.board_temp_c == pytest.approx(d_u.board_temp_c, rel=1e-4)
    assert d_c.heat_to_board_w + d_c.heat_to_top_w == pytest.approx(0.8, abs=1e-8)

    # Aluminum MCPCB stackup (1L + 130 W/mK aluminum core) should run much cooler than FR-4.
    res_alu = solve_coupled_electro_thermal_from_board(
        board_alu,
        net="3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        total_current_a=0.5,
        device_powers={"U1": 0.8},
        dx_mm=1.0,
        dy_mm=1.0,
        bounds_mm=board_bounds,
        use_cache=True,
    )
    assert res_alu.converged
    d_alu = res_alu.thermal_result.device_results[0]
    assert d_alu.junction_temp_c < d_c.junction_temp_c - 10.0


def test_2r_and_layer_k_input_validation() -> None:
    """Invalid 2R resistances or per-layer thermal k raise ValueError."""
    x, y = _uniform_grid(10.0, 10.0, dx_mm=2.0, dy_mm=2.0)
    valid_layer = [ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6)]

    with pytest.raises(ValueError, match="theta_jb_c_per_w"):
        solve_thermal_25d(
            layers=valid_layer,
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
            heat_sources=[
                HeatSourceSpec("U1", "TopLayer", (5.0, 5.0, 4.0, 4.0), 1.0, theta_jb_c_per_w=0.0)
            ],
        )

    with pytest.raises(ValueError, match="theta_jc_c_per_w"):
        solve_thermal_25d(
            layers=valid_layer,
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
            heat_sources=[
                HeatSourceSpec(
                    "U1",
                    "TopLayer",
                    (5.0, 5.0, 4.0, 4.0),
                    1.0,
                    theta_jb_c_per_w=10.0,
                    theta_jc_c_per_w=-1.0,
                )
            ],
        )

    with pytest.raises(ValueError, match="heatsink_rth_c_per_w"):
        solve_thermal_25d(
            layers=valid_layer,
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
            heat_sources=[
                HeatSourceSpec(
                    "U1",
                    "TopLayer",
                    (5.0, 5.0, 4.0, 4.0),
                    1.0,
                    theta_jb_c_per_w=10.0,
                    heatsink_rth_c_per_w=-2.0,
                )
            ],
        )

    with pytest.raises(ValueError, match="conductivities"):
        solve_thermal_25d(
            layers=[
                ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, k_diel_z_w_per_mk=0.0)
            ],
            x_coords_mm=x,
            y_coords_mm=y,
            dx_mm=2.0,
            dy_mm=2.0,
        )


# ===========================================================================
# Source: test_path_heating.py
# ===========================================================================


def test_local_heating_input_validation_and_empty_geometry() -> None:
    island = sh.box(0.0, 0.0, 6.0, 2.0)
    start = sh.box(0.0, 0.0, 1.0, 2.0)
    end = sh.box(5.0, 0.0, 6.0, 2.0)

    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=0.0, rise_c=10.0)
    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=-35.0, rise_c=10.0)
    with pytest.raises(ValueError, match="demand_a"):
        local_heating(island, start, end, demand_a=-1.0, copper_um=35.0, rise_c=10.0)
    with pytest.raises(ValueError, match="rise_c"):
        local_heating(island, start, end, demand_a=2.0, copper_um=35.0, rise_c=0.0)
    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=math.nan, rise_c=10.0)

    empty_res = local_heating(sh.Polygon(), start, end, demand_a=2.0, copper_um=35.0, rise_c=10.0)
    assert empty_res["status"] == "unchecked"
    assert empty_res["window_mm"] is None


def test_local_heating_kohlrausch_relation_on_uniform_strip() -> None:
    island = sh.box(0.0, 0.0, 6.0, 2.0)
    start = sh.box(0.0, 0.0, 1.0, 2.0)
    end = sh.box(5.0, 0.0, 6.0, 2.0)
    res = local_heating(island, start, end, demand_a=5.0, copper_um=35.0, rise_c=20.0)
    assert res["status"] in {"review", "blocked"}
    for mesh in res["meshes"]:
        v = mesh["drop_mv"] * 1e-3
        expected_equal = v**2 / (8.0 * _RHO_OHM_M * _K_W_MK)
        assert mesh["equal_pad_rise_c"] == pytest.approx(expected_equal, rel=1e-4)
        assert mesh["one_sink_rise_c"] == pytest.approx(4.0 * expected_equal, rel=1e-4)


# ===========================================================================
# Source: test_thermal_solver_reuse.py
# ===========================================================================


def test_native_cut_cells_reuse_thermal_factor_but_never_joule_power(monkeypatch):
    board = _make_board_with_ic_footprints()
    owner = CachedDiscretization(board, 1.0, 500_000)
    grid = owner.power_grid("VDD_3V3", True)
    assert grid.use_cut_cells
    built = []
    original = CachedThermalModel.from_specs

    def build(*args, **kwargs):
        model = original(*args, **kwargs)
        built.append(model)
        return model

    monkeypatch.setattr(CachedThermalModel, "from_specs", staticmethod(build))

    def run(current, watts=0.1, *, shared=True):
        return solve_coupled_electro_thermal_from_board(
            board,
            "VDD_3V3",
            source_refs=["U1"],
            sink_refs=["Q1"],
            total_current_a=current,
            dx_mm=1.0,
            dy_mm=1.0,
            discretization=grid if shared else None,
            heat_sources=[HeatSourceSpec("U1", "TopLayer", (10.0, 15.0, 2.0, 2.0), watts)],
        )

    low = run(1.0)
    factor = built[0]._lu_factor
    high = run(4.0)
    assert len(built) == 1 and factor is not None and built[0]._lu_factor is factor
    assert high.joule_power_w > low.joule_power_w
    changed = run(4.0, watts=0.25)
    assert len(built) == 2 and changed.peak_temp_c > high.peak_temp_c
    fresh = run(4.0, shared=False)
    assert high.converged and fresh.converged
    assert high.final_ir_result.max_ir_drop_v == pytest.approx(
        fresh.final_ir_result.max_ir_drop_v, abs=1e-11
    )
    np.testing.assert_allclose(
        high.thermal_result.temperature_c, fresh.thermal_result.temperature_c, atol=1e-8, rtol=0
    )


def test_small_rise_still_requires_final_linear_tolerance(monkeypatch):
    axis = np.arange(200, dtype=float)
    model = CachedThermalModel.from_specs(
        [ThermalLayerSpec("Top", 35e-6)],
        axis,
        axis,
        1.0,
        1.0,
        heat_sources=[HeatSourceSpec("U1", "Top", (100.0, 100.0), 1e-10)],
    )
    calls = []

    def solve(matrix, rhs, *, x0, rtol_override):
        calls.append(rtol_override)
        return np.zeros_like(rhs), "spsolve", 0.0

    monkeypatch.setattr(model, "_solve_spd", solve)
    model.solve_with_joule(rad_max_iter=8)
    assert calls[0] == 1e-4 and calls[-1] is None


# ===========================================================================
# Source: test_pcb_plate_convection.py
# ===========================================================================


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
    dt_top = result.temperature_c[0] - 25.0
    h_forced = pcb_forced_convection_h(2, length or 0.01, temp_rise_c=dt_top)
    h_nat_top = pcb_natural_convection_h(
        dt_top,
        0.01 * 0.004 / 0.028,
        "horizontal_up",
        half_short_side_m=0.002,
    )
    expected = (h_forced**3 + h_nat_top**3) ** (1.0 / 3.0)
    assert result.mean_h_conv_top_w_per_m2k == pytest.approx(expected.mean(), rel=1e-4)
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


# ===========================================================================
# Source: test_solver_v02.py
# ===========================================================================

T_1OZ = oz_to_m(1.0)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _two_layer_stackup() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 0, "copper", T_1OZ),
        StackupLayer("Core", 1, "dielectric", 1.5e-3),
        StackupLayer("BottomLayer", 2, "copper", T_1OZ),
    ]


def _loop_board(*, with_gnd: bool = True) -> BoardGeometry:
    """5V and 3V3 traces on Top, identical mirrored GND return traces on Bottom."""
    traces = [
        TraceSegment("5V", "TopLayer", (2.0, 5.0), (28.0, 5.0), 1.0),
        TraceSegment("3V3", "TopLayer", (2.0, 10.0), (28.0, 10.0), 0.5),
    ]
    pads = [
        Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
        Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        Pad("J1", "3", "3V3", "TopLayer", 2.0, 10.0, 1.0, 1.0),
        Pad("U2", "1", "3V3", "TopLayer", 28.0, 10.0, 1.0, 1.0),
    ]
    if with_gnd:
        traces.append(TraceSegment("GND", "BottomLayer", (2.0, 5.0), (28.0, 5.0), 1.0))
        pads += [
            Pad("J1", "2", "GND", "BottomLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "2", "GND", "BottomLayer", 28.0, 5.0, 1.5, 1.5),
        ]
    return BoardGeometry(
        name="loop",
        stackup=_two_layer_stackup(),
        traces=traces,
        pads=pads,
        components=[
            Component("U1", "c1", "TopLayer", 28.0, 5.0),
            Component("U9", "c9", "BottomLayer", 15.0, 2.0),
        ],
    )


def _via_result(resistance_ohm: float, current_a: float = 1.5) -> ViaCurrentResult:
    return ViaCurrentResult(
        via_id="V1",
        net="5V",
        x_mm=1.0,
        y_mm=2.0,
        start_layer="TopLayer",
        end_layer="BottomLayer",
        drill_mm=0.3,
        pad_mm=0.6,
        plating_m=20.0e-6,
        barrel_length_m=1.6e-3,
        resistance_ohm=resistance_ohm,
        current_a=current_a,
        joule_power_w=0.0,
    )


def test_natural_convection_h_physical_behaviour() -> None:
    rises = np.array([0.0, 5.0, 10.0, 20.0, 40.0, 80.0])
    h_up = ipc2152_natural_convection_h(rises, 0.025, "horizontal_up")
    h_down = ipc2152_natural_convection_h(rises, 0.025, "horizontal_down")
    h_vert = ipc2152_natural_convection_h(rises, 0.025, "vertical")
    for h in (h_up, h_down, h_vert):
        assert np.all(np.isfinite(h)) and np.all(h > 0.0)
        assert np.all(np.diff(h) > 0.0)  # stronger buoyancy with larger dT
    # Hot-side-up plates convect better than hot-side-down plates.
    assert np.all(h_up > h_down)
    # Textbook magnitude: 50x50 mm board (L = A/P = 12.5 mm) at dT = 20 C, hot side up.
    h_board = float(ipc2152_natural_convection_h(20.0, 0.0125, "horizontal_up"))
    assert 7.0 < h_board < 12.0
    # Laminar scaling: h ~ dT^(1/4) for the hot-up correlation.
    h10 = float(ipc2152_natural_convection_h(10.0, 0.05, "horizontal_up"))
    h40 = float(ipc2152_natural_convection_h(40.0, 0.05, "horizontal_up"))
    assert h40 / h10 == pytest.approx(4.0**0.25, rel=0.06)
    # Negative rises are treated by magnitude; scalar input returns a 0-d array.
    assert float(ipc2152_natural_convection_h(-10.0, 0.05)) == pytest.approx(h10)

    with pytest.raises(ValueError, match="char_length_m"):
        ipc2152_natural_convection_h(10.0, 0.0)
    with pytest.raises(ValueError, match="orientation"):
        ipc2152_natural_convection_h(10.0, 0.01, "sideways")


def _square_board_thermal(mats: ThermalMaterialProps) -> np.ndarray:
    nx = ny = 30
    xs = (np.arange(nx) + 0.5) * 1.0
    ys = (np.arange(ny) + 0.5) * 1.0
    layers = [
        ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=0.3, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", T_1OZ, copper_fill=0.8, z_mm=1.6),
    ]
    res = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        heat_sources=[HeatSourceSpec("U1", "TopLayer", (15.0, 15.0, 4.0, 4.0), 1.5)],
        materials=mats,
    )
    return res.temperature_c


def test_temp_dependent_convection_is_opt_in() -> None:
    assert ThermalMaterialProps().use_temp_dependent_convection is False
    baseline = _square_board_thermal(ThermalMaterialProps())
    explicit_off = _square_board_thermal(ThermalMaterialProps(use_temp_dependent_convection=False))
    np.testing.assert_array_equal(baseline, explicit_off)

    on = _square_board_thermal(ThermalMaterialProps(use_temp_dependent_convection=True))
    assert np.all(np.isfinite(on))
    assert not np.allclose(on, baseline)
    vertical = _square_board_thermal(
        ThermalMaterialProps(
            use_temp_dependent_convection=True,
            convection_orientation="vertical",
            convection_char_length_m=0.03,
        )
    )
    assert np.max(vertical) != pytest.approx(np.max(on), rel=1e-6)

    with pytest.raises(ValueError, match="convection_orientation"):
        _square_board_thermal(
            ThermalMaterialProps(use_temp_dependent_convection=True, convection_orientation="up")
        )


def _ipc_trace_current_for_rise(width_mm: float, target_rise_c: float) -> float:
    """Current (A) that heats an isolated 1 oz external trace to `target_rise_c` peak rise.

    Long-trace (2D cross-section) model: a 1 mm slice along the trace with insulated ends,
    80 mm of bare test board on either side, 0.25 mm cells.
    """
    dx = 0.25
    nx, ny = 4, 320
    xs = (np.arange(nx) + 0.5) * dx
    ys = (np.arange(ny) + 0.5) * dx
    n_w = max(1, int(math.ceil(width_mm / dx - 1e-9)))
    r0 = ny // 2 - n_w // 2
    fill = np.zeros((ny, nx))
    fill[r0 : r0 + n_w, :] = width_mm / (n_w * dx)
    layer = [ThermalLayerSpec("TopLayer", T_1OZ, copper_fill=fill, z_mm=0.0)]

    def peak_rise(q_w_per_m: float) -> float:
        q = np.zeros((1, ny, nx))
        q[0, r0 : r0 + n_w, :] = q_w_per_m * dx * 1e-3 / n_w
        res = solve_thermal_25d(
            layer,
            xs,
            ys,
            dx,
            dx,
            joule_power_map_w=q,
            materials=IPC2152_TEST_BOARD_PROPS,
            default_board_thickness_mm=IPC2152_TEST_BOARD_THICKNESS_MM,
            rad_max_iter=60,
            rad_tol_c=1e-4,
            solver="spsolve",
        )
        return float(np.max(res.temp_rise_c))

    q = 1.0
    for _ in range(25):
        rise = peak_rise(q)
        if abs(rise / target_rise_c - 1.0) < 1e-4:
            break
        q *= target_rise_c / rise
    rho_hot = copper_resistivity(25.0 + target_rise_c)
    return math.sqrt(q * width_mm * 1e-3 * T_1OZ / rho_hot)


IPC_WIDTHS_MM = (0.5, 1.0, 2.0, 4.0)


IPC_RISES_C = (10.0, 20.0, 30.0)


def test_device_intents_to_heat_sources_mapping() -> None:
    board = _loop_board()
    board.pads.append(Pad("U1", "3", "NC", "TopLayer", 26.0, 7.0, 0.5, 0.5))
    devices = [
        DevicePowerIntent("U1", dissipation_w=1.2),
        DevicePowerIntent("U9", dissipation_w=0.4),  # component only, no pads
        DevicePowerIntent("U2", dissipation_w=0.0),  # zero dissipation -> skipped
        DevicePowerIntent("J1", dissipation_w=None),  # unspecified -> skipped
        DevicePowerIntent("U404", dissipation_w=0.3),  # not on board -> skipped
    ]
    sources = device_intents_to_heat_sources(board, devices)
    assert [s.name for s in sources] == ["U1", "U9"]

    u1 = sources[0]
    # Pad bounding box: U1.1 (28,5, 1.5x1.5) + U1.2 on Bottom + U1.3 (26,7, 0.5x0.5).
    cx, cy, w, h = u1.region
    assert (cx - 0.5 * w, cx + 0.5 * w) == pytest.approx((25.75, 28.75))
    assert (cy - 0.5 * h, cy + 0.5 * h) == pytest.approx((4.25, 7.25))
    assert u1.layer == "TopLayer"  # two of three pads on Top
    assert u1.power_w == pytest.approx(1.2)

    u9 = sources[1]
    assert u9.region == pytest.approx((15.0, 2.0, 2.0, 2.0))
    assert u9.layer == "BottomLayer"

    with pytest.raises(ValueError, match="U404"):
        device_intents_to_heat_sources(board, devices, strict=True)


def _single_layer_board(traces: list[TraceSegment], polygons=()) -> BoardGeometry:
    return BoardGeometry(
        name="roi",
        stackup=[StackupLayer("TopLayer", 0, "copper", T_1OZ)],
        traces=traces,
        polygons=list(polygons),
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 5.0, 1.5, 1.5),
            Pad("U1", "1", "5V", "TopLayer", 28.0, 5.0, 1.5, 1.5),
        ],
    )


def _coarse(board: BoardGeometry, dx_mm: float = 0.5):
    return solve_dc_ir_from_board(
        board,
        "5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        v_source=5.0,
        total_current_a=3.0,
        dx_mm=dx_mm,
    )


# ===========================================================================
# Source: test_thermal_feedback.py
# ===========================================================================


@pytest.fixture
def trial():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 1.0)
    dc = dict(net="VDD_3V3", source_refs=["U1"], sink_refs=["Q1"], total_current_a=4.0)
    model = CachedThermalModel.from_specs(
        layers=[ThermalLayerSpec(s.name, s.thickness_m) for s in board.copper_layers()],
        x_coords_mm=grid.x_coords_mm,
        y_coords_mm=grid.y_coords_mm,
        dx_mm=grid.dx_mm,
        dy_mm=grid.dx_mm,
        ambient_temp_c=35.0,
        heat_sources=[HeatSourceSpec("U1", "TopLayer", (8, 13, 12, 17), 0.5)],
    )
    return board, dc, grid, model, 35.0


def test_feedback_matches_dc_recomputed_at_local_temperature(trial):
    board, dc, grid, model, ambient = trial
    ir, result, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert converged and iterations >= 2
    assert model.compute_device_self_rth_c_per_w()["U1"] > 0
    cold = solve_dc_ir_from_board(board, **dc, discretization=grid, temp_c=ambient)
    hot = solve_dc_ir_from_board(board, **dc, discretization=grid, temp_c=result.temperature_c)
    assert ir.max_ir_drop_v > cold.max_ir_drop_v
    assert ir.joule_power_map_w.sum() > cold.joule_power_map_w.sum()
    assert ir.max_ir_drop_v == pytest.approx(hot.max_ir_drop_v, rel=1e-4)
    np.testing.assert_allclose(ir.joule_power_map_w, hot.joule_power_map_w, rtol=2e-4, atol=1e-10)
    assert result.total_power_w == pytest.approx(0.5 + ir.joule_power_map_w.sum())


def test_feedback_reuses_full_thermal_solution_between_electrical_steps(trial, monkeypatch):
    model = trial[3]
    solve = model.solve_with_joule
    starts = []

    def track(**kwargs):
        seed = kwargs["_initial_delta_t_full"]
        assert kwargs["_feedback_update"] == bool(starts)
        if starts:
            np.testing.assert_array_equal(seed, model._last_delta_t_flat)
        starts.append(seed)
        return solve(**kwargs)

    monkeypatch.setattr(model, "solve_with_joule", track)
    _, _, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert converged and len(starts) == iterations >= 2
    assert starts[0] is None and np.any(starts[1])


def test_exhausted_iteration_budget_keeps_matching_losses_and_heat(trial, monkeypatch):
    monkeypatch.setattr(thermal_feedback, "_MAX_ITERATIONS", 1)
    ir, result, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert iterations == 1 and not converged
    assert result.total_power_w == pytest.approx(0.5 + ir.joule_power_map_w.sum())


def test_feedback_respects_cancellation_and_rejects_non_finite(trial, monkeypatch):
    import threading

    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    cancel_evt = threading.Event()
    cancel_evt.set()
    tok = current_cancel.set(cancel_evt)
    try:
        with pytest.raises(SolverWorkerError):
            thermal_feedback.solve_feedback(*trial)
    finally:
        current_cancel.reset(tok)

    board, dc, grid, model, ambient = trial
    orig_solve = model.solve_with_joule

    def _nan_solve(*args, **kwargs):
        from dataclasses import replace

        res = orig_solve(*args, **kwargs)
        bad = res.temperature_c.copy()
        bad[0, 0, 0] = np.nan
        return replace(res, temperature_c=bad)

    monkeypatch.setattr(model, "solve_with_joule", _nan_solve)
    with pytest.raises(ValueError, match="温度场无效"):
        thermal_feedback.solve_feedback(board, dc, grid, model, ambient)


def test_feedback_rejects_non_finite_joule_and_stops_on_runaway(trial, monkeypatch):
    from dataclasses import replace

    board, dc, grid, model, ambient = trial

    # 1. Runaway ceiling stops early with converged=False instead of exhausting _MAX_ITERATIONS
    orig_solve = model.solve_with_joule

    def _runaway_solve(*args, **kwargs):
        res = orig_solve(*args, **kwargs)
        hot = np.full_like(res.temperature_c, 300.0)
        return replace(res, temperature_c=hot)

    monkeypatch.setattr(model, "solve_with_joule", _runaway_solve)
    _, _, iterations, converged = thermal_feedback.solve_feedback(board, dc, grid, model, ambient)
    assert iterations == 1
    assert converged is False

    # 2. Non-finite Joule power map raises ValueError before entering thermal solver
    monkeypatch.setattr(model, "solve_with_joule", orig_solve)
    orig_from_board = thermal_feedback.CachedDCIRModel.from_board

    def _bad_dc_from_board(*args, **kwargs):
        rail = orig_from_board(*args, **kwargs)
        orig_ir = rail.solve_with_temperature

        def _nan_ir(*a, **kw):
            ir_res = orig_ir(*a, **kw)
            bad_p = ir_res.joule_power_map_w.copy()
            bad_p[0, 0, 0] = np.nan
            return replace(ir_res, joule_power_map_w=bad_p)

        monkeypatch.setattr(rail, "solve_with_temperature", _nan_ir)
        return rail

    monkeypatch.setattr(thermal_feedback.CachedDCIRModel, "from_board", _bad_dc_from_board)
    with pytest.raises(ValueError, match="焦耳热功率场无效"):
        thermal_feedback.solve_feedback(board, dc, grid, model, ambient)


def test_forced_convection_film_temperature_and_array_guards() -> None:
    # Scalar default (temp_rise_c=0.0) matches explicit temp_rise_c=0.0 and returns float.
    h0 = pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0)
    assert isinstance(h0, float)
    assert h0 == pytest.approx(pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=0.0))

    # Film temperature T_f = T_amb + 0.5 * dT shifts air properties identically to raising T_amb by 0.5 * dT.
    h_hot_scalar = pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=80.0)
    h_at_film_amb = pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=65.0, temp_rise_c=0.0)
    assert isinstance(h_hot_scalar, float)
    assert h_hot_scalar == pytest.approx(h_at_film_amb, rel=1e-12)
    assert h_hot_scalar != pytest.approx(h0, rel=1e-3)

    # Array temp_rise_c returns matching ndarray and matches element-wise scalar values.
    rises = np.array([[0.0, 40.0], [80.0, 100.0]], dtype=np.float64)
    h_arr = pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=rises)
    assert isinstance(h_arr, np.ndarray)
    assert h_arr.shape == rises.shape
    for idx in np.ndindex(rises.shape):
        assert h_arr[idx] == pytest.approx(
            pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=float(rises[idx])),
            rel=1e-12,
        )

    # Zero airflow yields exact 0.0 for both scalar and array inputs.
    assert pcb_forced_convection_h(0.0, 0.05, temp_rise_c=50.0) == 0.0
    zero_arr = pcb_forced_convection_h(0.0, 0.05, temp_rise_c=rises)
    assert isinstance(zero_arr, np.ndarray)
    np.testing.assert_array_equal(zero_arr, np.zeros_like(rises))

    # Guard film_k <= 0.0, non-finite film_k, and Re_L > 1e7 on array inputs.
    with pytest.raises(ValueError, match="Film temperature"):
        pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=np.array([0.0, -700.0]))
    with pytest.raises(ValueError, match="Film temperature"):
        pcb_forced_convection_h(2.0, 0.05, ambient_temp_c=25.0, temp_rise_c=np.array([0.0, math.nan]))
    with pytest.raises(ValueError, match="Re_L <= 1e7"):
        pcb_forced_convection_h(200.0, 1.0, ambient_temp_c=25.0, temp_rise_c=np.array([0.0, 10.0]))


def test_mixed_convection_churchill_usagi_board_and_2r_package() -> None:
    layers = [ThermalLayerSpec("top", 35e-6, 1.0)]
    xs = np.arange(10.0)
    ys = np.arange(10.0)
    power = np.full((1, 10, 10), 2e-3)

    # Moderate airflow (0.4 m/s) where forced and natural convection are comparable.
    res_mixed = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            airflow_m_per_s=0.4,
            airflow_side="top",
            include_radiation=False,
        ),
        joule_power_map_w=power,
    )
    dt_top = res_mixed.temperature_c[0] - 25.0
    h_forced = pcb_forced_convection_h(0.4, 0.01, temp_rise_c=dt_top)
    h_nat = pcb_natural_convection_h(
        dt_top,
        0.01 * 0.01 / 0.04,
        "horizontal_up",
        half_short_side_m=0.005,
    )
    blended = (h_forced**3 + h_nat**3) ** (1.0 / 3.0)
    assert res_mixed.mean_h_conv_top_w_per_m2k == pytest.approx(blended.mean(), rel=1e-4)
    assert res_mixed.mean_h_conv_top_w_per_m2k > float(np.maximum(h_forced, h_nat).mean())
    assert abs(res_mixed.heat_balance_error_w) < 1e-7

    # Explicit forced override must remain untouched.
    res_override = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            airflow_m_per_s=0.4,
            airflow_side="top",
            forced_h_conv_top_override_w_per_m2k=42.0,
            include_radiation=False,
        ),
        joule_power_map_w=power,
    )
    assert res_override.mean_h_conv_top_w_per_m2k == pytest.approx(42.0)

    # 2R package case under mixed convection converges cleanly with exact heat balance.
    pkg = HeatSourceSpec(
        name="U1",
        layer="top",
        region=(3.0, 3.0, 7.0, 7.0),
        power_w=0.8,
        theta_jb_c_per_w=15.0,
        theta_jc_c_per_w=4.0,
        body_area_mm2=16.0,
    )
    res_pkg_still = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            airflow_m_per_s=0.0,
            airflow_side="top",
            include_radiation=False,
        ),
        heat_sources=[pkg],
    )
    res_pkg_mixed = solve_thermal_25d(
        layers,
        xs,
        ys,
        1.0,
        1.0,
        materials=ThermalMaterialProps(
            small_board_convection=True,
            airflow_m_per_s=0.8,
            airflow_side="top",
            include_radiation=False,
        ),
        heat_sources=[pkg],
    )
    assert res_pkg_mixed.boundary_converged is True
    assert abs(res_pkg_mixed.heat_balance_error_w) < 1e-7
    assert res_pkg_mixed.device_results[0].junction_temp_c < res_pkg_still.device_results[0].junction_temp_c
    assert res_pkg_mixed.device_results[0].heat_to_top_w > res_pkg_still.device_results[0].heat_to_top_w


def test_2r_package_per_package_case_emissivity() -> None:
    layers = [ThermalLayerSpec("top", 35e-6, 1.0)]
    xs = np.arange(12.0)
    ys = np.arange(12.0)

    def _solve(case_eps: float | None, *, include_rad: bool = True, board_eps: float = 0.85):
        pkg = HeatSourceSpec(
            name="U1",
            layer="top",
            region=(4.0, 4.0, 8.0, 8.0),
            power_w=1.0,
            theta_jb_c_per_w=20.0,
            theta_jc_c_per_w=3.0,
            body_area_mm2=100.0,
            case_emissivity=case_eps,
        )
        return solve_thermal_25d(
            layers,
            xs,
            ys,
            1.0,
            1.0,
            materials=ThermalMaterialProps(
                emissivity=board_eps,
                include_radiation=include_rad,
                h_conv_top_w_per_m2k=10.0,
                h_conv_bottom_w_per_m2k=10.0,
            ),
            heat_sources=[pkg],
        )

    res_default = _solve(None, board_eps=0.85)
    res_same = _solve(0.85, board_eps=0.85)
    res_epoxy = _solve(0.95, board_eps=0.85)
    res_metal = _solve(0.05, board_eps=0.85)
    res_zero = _solve(0.0, board_eps=0.85)

    # Unset case_emissivity inherits mats.emissivity.
    assert res_default.device_results[0].junction_temp_c == pytest.approx(
        res_same.device_results[0].junction_temp_c, rel=1e-10
    )
    assert res_default.device_results[0].heat_to_top_w == pytest.approx(
        res_same.device_results[0].heat_to_top_w, rel=1e-10
    )
    # Higher case emissivity increases radiative cooling from package top and lowers Tj.
    assert res_epoxy.device_results[0].heat_to_top_w > res_metal.device_results[0].heat_to_top_w
    assert res_metal.device_results[0].heat_to_top_w > res_zero.device_results[0].heat_to_top_w
    assert res_epoxy.device_results[0].junction_temp_c < res_metal.device_results[0].junction_temp_c
    assert res_metal.device_results[0].junction_temp_c < res_zero.device_results[0].junction_temp_c
    assert abs(res_epoxy.heat_balance_error_w) < 1e-7
    assert abs(res_metal.heat_balance_error_w) < 1e-7

    # include_radiation=False disables package radiation even if case_emissivity is set.
    res_no_rad_hi = _solve(0.95, include_rad=False)
    res_no_rad_lo = _solve(0.0, include_rad=False)
    assert res_no_rad_hi.device_results[0].junction_temp_c == pytest.approx(
        res_no_rad_lo.device_results[0].junction_temp_c, rel=1e-12
    )

    # Invalid case_emissivity values must raise ValueError.
    for bad_eps in (-0.01, 1.01, math.nan, math.inf):
        with pytest.raises(ValueError, match="case_emissivity"):
            _solve(bad_eps)


def test_feedback_divergence_early_exit_and_heat_balance_guard(trial, monkeypatch) -> None:
    from dataclasses import replace

    board, dc, grid, model, ambient = trial
    orig_solve = model.solve_with_joule

    # 1. Three-step diverging residuals and rising peak temperature stop early at iteration 4.
    call_idx = 0
    step_temps = [45.0, 52.0, 66.0, 92.0, 130.0]

    def _diverging_solve(*args, **kwargs):
        nonlocal call_idx
        res = orig_solve(*args, **kwargs)
        t_val = step_temps[min(call_idx, len(step_temps) - 1)]
        call_idx += 1
        t_arr = np.full_like(res.temperature_c, t_val)
        return replace(
            res,
            temperature_c=t_arr,
            peak_temp_c=t_val,
            boundary_converged=True,
            heat_balance_error_w=0.0,
        )

    monkeypatch.setattr(model, "solve_with_joule", _diverging_solve)
    _, _, iterations, converged = thermal_feedback.solve_feedback(board, dc, grid, model, ambient)
    assert iterations == 4
    assert converged is False

    # 2. Large heat_balance_error_w prevents false convergence even when residual <= _TOL_C.
    def _bad_balance_solve(*args, **kwargs):
        res = orig_solve(*args, **kwargs)
        return replace(res, boundary_converged=True, heat_balance_error_w=0.05)

    monkeypatch.setattr(model, "solve_with_joule", _bad_balance_solve)
    monkeypatch.setattr(thermal_feedback, "_MAX_ITERATIONS", 5)
    _, _, iterations_hb, converged_hb = thermal_feedback.solve_feedback(
        board, dc, grid, model, ambient
    )
    assert iterations_hb == 5
    assert converged_hb is False
