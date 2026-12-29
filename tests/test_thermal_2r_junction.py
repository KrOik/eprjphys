"""Tests for coupled 2.5D JEDEC 2-Resistor (2R) junction thermal nodes, EPAD localization,
and per-layer anisotropic stackup conductivity."""

from __future__ import annotations

import numpy as np
import pytest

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
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    extract_device_heat_sources_from_board,
    solve_coupled_electro_thermal_from_board,
    solve_thermal_25d,
)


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


# ---------------------------------------------------------------------------
# 1. Exact analytical 2R closed-form verification
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 2. Energy conservation with radiation + multi-device mixed 2R & surface
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 3. Physical trends: Heatsink vs Thermal Vias heat split
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 4. EPAD localization vs full-body smearing
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 5. Over-temp flagging & surface theta_ja fallback
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 6. Per-layer thermal_k_xy / thermal_k_z (MCPCB vs FR-4)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 7. Board integration: package matching, EPAD detection, stackup k, cache parity
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 8. Input validation
# ---------------------------------------------------------------------------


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
