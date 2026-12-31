"""Independent analytical verification benchmarks for 3D PCB multiphysics solvers.

Each benchmark documents the closed-form equation, modeling assumptions,
boundary conditions, SI/PCB unit conversions, zero/extreme inputs, and
material parameter sensitivities, comparing the 3D voxel FVM solvers against
independent analytical reference calculations.
"""

from __future__ import annotations

import math
import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    StackupLayer,
)
from eprjphys.services import board_voxel_3d_electrothermal as _et_mod
from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_electrothermal,
)
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient

# Unit conversion constants
MM_TO_M = 1.0e-3
OZ_TO_M = 35.0e-6  # Nominal IPC 1 oz copper foil thickness (35 um = 3.5e-5 m)


def _uniform_bar_board(
    *,
    lx_mm: float = 40.0,
    ly_mm: float = 4.0,
    t_cu_m: float = 1.0 * OZ_TO_M,
    t_diel_m: float = 0.73e-3,
    bar_y0_mm: float = 2.05,
    bar_y1_mm: float = 2.95,
    with_bottom_gnd_plane: bool = False,
) -> BoardGeometry:
    """Construct a rectangular 2-layer board with a uniform 1D copper bar on TopLayer."""
    polygons = [
        CopperPolygon(
            net="VCC",
            layer="TopLayer",
            exterior_mm=((0.0, bar_y0_mm), (lx_mm, bar_y0_mm), (lx_mm, bar_y1_mm), (0.0, bar_y1_mm)),
        )
    ]
    nets = {"VCC": NetInfo(name="VCC", is_power=True)}
    if with_bottom_gnd_plane:
        polygons.append(
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (lx_mm, 0.0), (lx_mm, ly_mm), (0.0, ly_mm)),
            )
        )
        nets["GND"] = NetInfo(name="GND", is_ground=True)
    return BoardGeometry(
        name="analytical_bar_board",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=t_cu_m),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=t_diel_m, material="FR4"),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=t_cu_m),
        ],
        nets=nets,
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (lx_mm, 0.0), (lx_mm, ly_mm), (0.0, ly_mm))),
        polygons=polygons,
    )


def _uniform_slab_board(
    *,
    lx_mm: float = 20.0,
    ly_mm: float = 20.0,
    lz_mm: float = 1.6,
    all_fr4: bool = True,
    t_cu_m: float = 35e-6,
) -> BoardGeometry:
    """Construct a rectangular slab board (all-FR4 or full-copper planes)."""
    if all_fr4:
        t_diel = lz_mm * MM_TO_M - 2.0 * 1e-6
        stackup = [
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=1e-6),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=t_diel, material="FR4"),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=1e-6),
        ]
        polygons = []
    else:
        t_diel = lz_mm * MM_TO_M - 2.0 * t_cu_m
        stackup = [
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=t_cu_m),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=t_diel, material="FR4"),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=t_cu_m),
        ]
        polygons = [
            CopperPolygon(
                net="GND",
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (lx_mm, 0.0), (lx_mm, ly_mm), (0.0, ly_mm)),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (lx_mm, 0.0), (lx_mm, ly_mm), (0.0, ly_mm)),
            ),
        ]
    return BoardGeometry(
        name="analytical_slab_board",
        source_eda="jlc-eprj3",
        stackup=stackup,
        nets={"GND": NetInfo(name="GND", is_ground=True)},
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (lx_mm, 0.0), (lx_mm, ly_mm), (0.0, ly_mm))),
        polygons=polygons,
    )


# ---------------------------------------------------------------------------
# Benchmark 1: Uniform Copper Bar DC Resistance (R = rho * L / (W * t))
# ---------------------------------------------------------------------------


def test_analytical_uniform_copper_bar_dc_ir_and_joule() -> None:
    """Verify uniform copper bar R = L / (sigma * W * t), dV = I*R, P = I^2*R.

    Assumptions & boundaries:
    - Straight 1D copper bar along x on TopLayer (y in [2.05, 2.95] mm inside
      row iy=2 of width dy = 1.0 mm on a 40 mm x 4 mm board with ny=4).
    - Dielectric isolation sigma_fr4 = 1e-12 S/m << sigma_cu = 5.8e7 S/m.
    - Thin-foil ratio phi = t_cu / dz in [0.02, 0.95] (t_cu=35 um, dz=0.4 mm).
    - Continuum limit R_inf = L / (sigma * W * t); discrete FVM bar matches
      L_eff = (ix_snk - ix_src) * dx to < 1e-8 and converges O(1/nx) to L_nom.
    """
    lx_mm, ly_mm = 40.0, 8.0
    t_cu_m = 1.0 * OZ_TO_M  # 35 um
    sigma_cu = 5.8e7        # S/m
    w_m = 2.0 * MM_TO_M     # 1 voxel row width dy = 8.0 / 4 = 2.0 mm
    board = _uniform_bar_board(
        lx_mm=lx_mm,
        ly_mm=ly_mm,
        t_cu_m=t_cu_m,
        bar_y0_mm=4.05,
        bar_y1_mm=5.95,
    )

    # Continuum convergence across nx = 16 -> 32 -> 64 with fixed physical ports
    x_src_mm, x_snk_mm = 2.0, 38.0
    l_nom_m = (x_snk_mm - x_src_mm) * MM_TO_M
    r_continuum = l_nom_m / (sigma_cu * w_m * t_cu_m)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": x_src_mm, "y_mm": 5.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": x_snk_mm, "y_mm": 5.0},
    ]

    cont_errs: list[float] = []
    for nx in (16, 32, 64):
        res = _et_mod.solve_board_voxel_3d_dc_ir(
            board,
            nx=nx,
            ny=4,
            current_a=5.0,
            sigma_cu_s_m=sigma_cu,
            ports=ports,
        )
        assert res["converged"] is True
        assert res["kcl_err_rel"] < 1e-10

        dx_m = (lx_mm * MM_TO_M) / nx
        l_eff_m = (res["snk_voxel"][2] - res["src_voxel"][2]) * dx_m
        r_discrete = l_eff_m / (sigma_cu * w_m * t_cu_m)

        assert res["r_dc_ohm"] == pytest.approx(r_discrete, rel=1e-8)
        assert res["v_drop_v"] == pytest.approx(5.0 * r_discrete, rel=1e-8)
        assert res["p_joule_w"] == pytest.approx(25.0 * r_discrete, rel=1e-8)
        cont_errs.append(abs(res["r_dc_ohm"] - r_continuum) / r_continuum)

    # Continuum approximation error shrinks monotonically with nx refinement
    assert cont_errs[2] < cont_errs[0]
    assert cont_errs[2] < 0.03

    # Also verify electrothermal with tcr=0 matches DC IR
    et_zero_tcr = solve_board_voxel_3d_electrothermal(
        board,
        nx=32,
        ny=4,
        current_a=5.0,
        tcr_cu_per_k=0.0,
        sigma_cu_s_m=sigma_cu,
        ports=ports,
    )
    dc_32 = _et_mod.solve_board_voxel_3d_dc_ir(
        board, nx=32, ny=4, current_a=5.0, sigma_cu_s_m=sigma_cu, ports=ports
    )
    assert et_zero_tcr["r_hot_ohm"] == pytest.approx(dc_32["r_dc_ohm"], rel=1e-9)
    assert et_zero_tcr["v_drop_hot_v"] == pytest.approx(dc_32["v_drop_v"], rel=1e-9)


def test_analytical_copper_bar_materials_thickness_units_and_extremes() -> None:
    """Verify 1oz->2oz thickness scaling, conductivity scaling, 0 A, and high I."""
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": 2.0, "y_mm": 5.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": 38.0, "y_mm": 5.0},
    ]
    b_1oz = _uniform_bar_board(ly_mm=8.0, t_cu_m=1.0 * OZ_TO_M, bar_y0_mm=4.05, bar_y1_mm=5.95)
    b_2oz = _uniform_bar_board(ly_mm=8.0, t_cu_m=2.0 * OZ_TO_M, bar_y0_mm=4.05, bar_y1_mm=5.95)

    r1 = _et_mod.solve_board_voxel_3d_dc_ir(b_1oz, nx=20, ny=4, current_a=2.0, ports=ports)
    r2 = _et_mod.solve_board_voxel_3d_dc_ir(b_2oz, nx=20, ny=4, current_a=2.0, ports=ports)
    assert r2["r_dc_ohm"] == pytest.approx(0.5 * r1["r_dc_ohm"], rel=1e-8)

    # Halving conductivity doubles resistance
    r_half_sig = _et_mod.solve_board_voxel_3d_dc_ir(
        b_1oz, nx=20, ny=4, current_a=2.0, sigma_cu_s_m=2.9e7, ports=ports
    )
    assert r_half_sig["r_dc_ohm"] == pytest.approx(2.0 * r1["r_dc_ohm"], rel=1e-8)

    # Zero-current limit: 0 V drop, 0 W Joule heat, clean convergence
    r_zero_i = solve_board_voxel_3d_electrothermal(
        b_1oz, nx=20, ny=4, current_a=0.0, ports=ports
    )
    assert r_zero_i["converged"] is True
    assert r_zero_i["v_drop_hot_v"] == pytest.approx(0.0, abs=1e-15)
    assert r_zero_i["p_joule_w"] == pytest.approx(0.0, abs=1e-15)
    assert r_zero_i["t_max_c"] == pytest.approx(25.0, abs=1e-12)

    # High-current (20 A) quadratic Joule scaling (tcr=0)
    r_hi = _et_mod.solve_board_voxel_3d_dc_ir(b_1oz, nx=20, ny=4, current_a=20.0, ports=ports)
    assert r_hi["p_joule_w"] == pytest.approx(100.0 * r1["p_joule_w"], rel=1e-8)


# ---------------------------------------------------------------------------
# Benchmark 2: 1D Steady-State Conduction with Dual-Face Convection
# ---------------------------------------------------------------------------


def test_analytical_1d_steady_conduction_dual_face_convection() -> None:
    """Verify 1D slab steady-state thermal resistance & Biot limits.

    Assumptions & boundaries:
    - Uniform 20 mm x 20 mm all-FR4 slab (lateral boundaries adiabatic) with
      uniform planar heat source over the entire TopLayer [0,20]x[0,20] mm.
    - Dual-face Robin convection h_top = h_bot = h to T_amb.
    - Exact 1D FVM top-cell rise:
        dT_top = (P / A) / (1 / R''_up + 1 / R''_down)
      where R''_up = 1/h + dz/(2*k_z), R''_down = 1/h + (L_z - dz/2)/k_z.
    - Low-Biot limit (Bi = h*L_z/k_z << 1): dT -> P / (2*h*A).
    """
    lx_mm, ly_mm, lz_mm = 20.0, 20.0, 1.6
    area_m2 = (lx_mm * MM_TO_M) * (ly_mm * MM_TO_M)
    lz_m = lz_mm * MM_TO_M
    k_fr4_z = 0.35
    power_w = 2.0
    t_amb_c = 25.0
    board = _uniform_slab_board(lx_mm=lx_mm, ly_mm=ly_mm, lz_mm=lz_mm, all_fr4=True)
    full_region = [
        {
            "id": "PLANAR_SRC",
            "provenance": "explicit_region",
            "layer": "TopLayer",
            "x_mm": 10.0,
            "y_mm": 10.0,
            "width_mm": lx_mm,
            "height_mm": ly_mm,
            "power_w": power_w,
        }
    ]

    # 1. Finite-Biot 1D conduction + convection (Bi = 100 * 0.0016 / 0.35 = 0.457)
    h_finite = 100.0
    res_bi = solve_board_voxel_3d_thermal(
        board,
        nx=8,
        ny=8,
        h_conv_w_m2k=h_finite,
        t_amb_c=t_amb_c,
        k_fr4_z=k_fr4_z,
        heat_sources=full_region,
    )
    nz = res_bi["grid"][2]
    dz_m = lz_m / nz
    r_up = 1.0 / h_finite + 0.5 * dz_m / k_fr4_z
    r_down = 1.0 / h_finite + (lz_m - 0.5 * dz_m) / k_fr4_z
    dt_exact_1d = (power_w / area_m2) / (1.0 / r_up + 1.0 / r_down)
    assert res_bi["t_max_voxel_c"] - t_amb_c == pytest.approx(dt_exact_1d, rel=1e-8)

    # 2. Low-Biot limit (thin 0.4 mm slab, h = 10 W/(m^2 K), Bi = 0.005)
    thin_board = _uniform_slab_board(lx_mm=lx_mm, ly_mm=ly_mm, lz_mm=0.4, all_fr4=True)
    h_low = 10.0
    res_low = solve_board_voxel_3d_thermal(
        thin_board,
        nx=8,
        ny=8,
        h_conv_w_m2k=h_low,
        t_amb_c=t_amb_c,
        k_fr4_z=0.8,
        heat_sources=full_region,
    )
    dt_lumped = power_w / (2.0 * h_low * area_m2)
    assert res_low["t_max_voxel_c"] - t_amb_c == pytest.approx(dt_lumped, rel=5e-3)

    # 3. 0 W limit -> 0 K rise
    zero_region = [{**full_region[0], "power_w": 0.0}]
    res_zero = solve_board_voxel_3d_thermal(
        board, nx=8, ny=8, h_conv_w_m2k=h_low, t_amb_c=t_amb_c, heat_sources=zero_region
    )
    assert res_zero["t_max_voxel_c"] == pytest.approx(t_amb_c, abs=1e-12)

    # 4. Material sensitivity: increasing k_fr4_z reduces top-layer temperature rise
    res_high_kz = solve_board_voxel_3d_thermal(
        board,
        nx=8,
        ny=8,
        h_conv_w_m2k=h_finite,
        t_amb_c=t_amb_c,
        k_fr4_z=1.4,
        heat_sources=full_region,
    )
    assert res_high_kz["t_max_voxel_c"] < res_bi["t_max_voxel_c"]

    # 5. Material sensitivity: increasing k_cu on localized source with copper planes lowers Tmax
    cu_board = _uniform_slab_board(lx_mm=lx_mm, ly_mm=ly_mm, lz_mm=lz_mm, all_fr4=False)
    spot_src = [
        {
            "id": "SPOT",
            "provenance": "explicit_region",
            "layer": "TopLayer",
            "x_mm": 10.0,
            "y_mm": 10.0,
            "width_mm": 4.0,
            "height_mm": 4.0,
            "power_w": 2.0,
        }
    ]
    res_kcu_lo = solve_board_voxel_3d_thermal(
        cu_board, nx=12, ny=12, k_cu=192.5, heat_sources=spot_src
    )
    res_kcu_hi = solve_board_voxel_3d_thermal(
        cu_board, nx=12, ny=12, k_cu=385.0, heat_sources=spot_src
    )
    assert res_kcu_hi["t_max_voxel_c"] < res_kcu_lo["t_max_voxel_c"]


# ---------------------------------------------------------------------------
# Benchmark 3: Single Thermal Capacitance (0D Lumped) Step, Cooling & Pulse
# ---------------------------------------------------------------------------


def test_analytical_0d_lumped_capacitance_step_cooling_and_pulse() -> None:
    """Verify 3D transient FVM against 0D RC exponential step & cooling solutions.

    Assumptions & boundaries:
    - Uniform 20 mm x 20 mm x 0.4 mm all-FR4 slab (k_z = 0.8 W/(m*K),
      h_top = h_bot = 10 W/(m^2*K) -> Bi = 0.005 << 0.1).
    - Thermal capacitance C_th = rho_cp * L_x * L_y * L_z.
    - Convective thermal resistance R_th = 1 / (2 * h * A), time constant tau = R_th * C_th.
    - Step heating: T(t) = T_amb + P*R_th*(1 - exp(-t/tau)).
    - Cooling:      T(t) = T_amb + (T_init - T_amb)*exp(-t/tau).
    - Pulse:        Exact global energy balance E_stored + E_conv == P * t_on.
    """
    lx_mm, ly_mm, lz_mm = 20.0, 20.0, 0.4
    area_m2 = (lx_mm * MM_TO_M) * (ly_mm * MM_TO_M)
    vol_m3 = area_m2 * (lz_mm * MM_TO_M)
    rho_cp = 1.8e6
    h_conv = 10.0
    t_amb_c = 25.0
    power_w = 2.0

    c_th = rho_cp * vol_m3
    r_th = 1.0 / (2.0 * h_conv * area_m2)
    tau_s = r_th * c_th  # 125 * 0.288 = 36.0 s

    board = _uniform_slab_board(lx_mm=lx_mm, ly_mm=ly_mm, lz_mm=lz_mm, all_fr4=True)
    full_region = [
        {
            "id": "PLANAR_SRC",
            "provenance": "explicit_region",
            "layer": "TopLayer",
            "x_mm": 10.0,
            "y_mm": 10.0,
            "width_mm": lx_mm,
            "height_mm": ly_mm,
            "power_w": power_w,
        }
    ]

    # 1. Step heating with Crank-Nicolson & Backward Euler timestep convergence
    t_end_s = tau_s
    t_step_exact = t_amb_c + power_w * r_th * (1.0 - math.exp(-t_end_s / tau_s))

    res_cn = solve_board_voxel_3d_transient(
        board,
        nx=8,
        ny=8,
        t_end_s=t_end_s,
        n_steps=24,
        h_conv_w_m2k=h_conv,
        t_amb_c=t_amb_c,
        t_init_c=t_amb_c,
        k_fr4_z=0.8,
        rho_cp_fr4=rho_cp,
        waveform="step",
        time_scheme="crank_nicolson",
        heat_sources=full_region,
    )
    assert res_cn["energy_err_rel"] < 1e-8
    assert res_cn["monotone"] is True
    assert res_cn["t_end_max_c"] == pytest.approx(t_step_exact, rel=5e-3)

    be_errs = []
    for n_steps in (12, 48, 192):
        res_be = solve_board_voxel_3d_transient(
            board,
            nx=8,
            ny=8,
            t_end_s=t_end_s,
            n_steps=n_steps,
            h_conv_w_m2k=h_conv,
            t_amb_c=t_amb_c,
            t_init_c=t_amb_c,
            k_fr4_z=0.8,
            rho_cp_fr4=rho_cp,
            waveform="step",
            time_scheme="backward_euler",
            heat_sources=full_region,
        )
        assert res_be["energy_err_rel"] < 1e-8
        be_errs.append(abs(res_be["t_end_max_c"] - t_step_exact))
    assert be_errs[2] < be_errs[1] < be_errs[0]
    assert abs(res_be["t_end_max_c"] - t_step_exact) / (t_step_exact - t_amb_c) < 1e-2

    # 2. Material sensitivity: doubling rho_cp doubles tau -> matches exp(-0.5)
    t_double_rcp_exact = t_amb_c + power_w * r_th * (1.0 - math.exp(-t_end_s / (2.0 * tau_s)))
    res_double_c = solve_board_voxel_3d_transient(
        board,
        nx=8,
        ny=8,
        t_end_s=t_end_s,
        n_steps=24,
        h_conv_w_m2k=h_conv,
        t_amb_c=t_amb_c,
        t_init_c=t_amb_c,
        k_fr4_z=0.8,
        rho_cp_fr4=2.0 * rho_cp,
        waveform="step",
        time_scheme="crank_nicolson",
        heat_sources=full_region,
    )
    assert res_double_c["t_end_max_c"] == pytest.approx(t_double_rcp_exact, rel=5e-3)

    # 3. Cooling from elevated initial temperature with 0 W power
    t_init_c = 85.0
    t_cool_exact = t_amb_c + (t_init_c - t_amb_c) * math.exp(-t_end_s / tau_s)
    zero_region = [{**full_region[0], "power_w": 0.0}]
    res_cool = solve_board_voxel_3d_transient(
        board,
        nx=8,
        ny=8,
        t_end_s=t_end_s,
        n_steps=24,
        h_conv_w_m2k=h_conv,
        t_amb_c=t_amb_c,
        t_init_c=t_init_c,
        k_fr4_z=0.8,
        rho_cp_fr4=rho_cp,
        waveform="cooling",
        time_scheme="crank_nicolson",
        heat_sources=zero_region,
    )
    assert res_cool["provenance"]["conservation"]["passed"] is True
    assert res_cool["energy_err_rel"] < 1e-8
    assert res_cool["t_curve_c"][-1] < res_cool["t_curve_c"][0]
    assert res_cool["t_end_max_c"] == pytest.approx(t_cool_exact, rel=5e-3)

    # 4. Pulse heating/cooling energy conservation (non-monotonic curve must pass!)
    res_pulse = solve_board_voxel_3d_transient(
        board,
        nx=8,
        ny=8,
        t_end_s=30.0,
        n_steps=30,
        t_on_s=10.0,
        h_conv_w_m2k=h_conv,
        t_amb_c=t_amb_c,
        t_init_c=t_amb_c,
        k_fr4_z=0.8,
        rho_cp_fr4=rho_cp,
        waveform="pulse",
        time_scheme="backward_euler",
        heat_sources=full_region,
    )
    assert res_pulse["provenance"]["conservation"]["passed"] is True
    assert res_pulse["energy_err_rel"] < 1e-8
    assert max(res_pulse["t_curve_c"]) > res_pulse["t_curve_c"][-1]


# ---------------------------------------------------------------------------
# Benchmark 4: Constant-Current TCR Electrothermal Fixed Point
# ---------------------------------------------------------------------------


def test_analytical_constant_current_tcr_feedback_fixed_point() -> None:
    """Verify constant-current Joule + TCR electrothermal fixed point.

    Governing fixed-point model (constant current I, T_ref = T_amb):
        R(T) = R_0 * (1 + alpha * (T - T_amb))
        T_ss - T_amb = P_joule * R_th = I^2 * R(T_ss) * R_th
    Closed-form solution (for alpha * I^2 * R_0 * R_th < 1):
        dT_ss = (I^2 * R_0 * R_th) / (1 - alpha * I^2 * R_0 * R_th)
        R_hot = R_0 / (1 - alpha * I^2 * R_0 * R_th)

    Geometry: Compact 10 mm x 4 mm board (smaller than copper thermal healing
    length L_H ~ 19 mm) with a 1D VCC bar on TopLayer and an electrically
    insulated full GND thermal spreading plane on BottomLayer so temperature
    is nearly uniform (R_th ~ 1 / (2 * h * A)).
    """
    lx_mm, ly_mm = 10.0, 8.0
    area_m2 = (lx_mm * MM_TO_M) * (ly_mm * MM_TO_M)
    t_cu_m = 35e-6
    sigma_cu = 5.8e7
    h_conv = 50.0
    t_amb_c = 25.0
    nx, ny = 10, 4
    dx_m = (lx_mm * MM_TO_M) / nx
    dy_m = (ly_mm * MM_TO_M) / ny

    board = _uniform_bar_board(
        lx_mm=lx_mm,
        ly_mm=ly_mm,
        t_cu_m=t_cu_m,
        t_diel_m=0.33e-3,
        bar_y0_mm=4.05,
        bar_y1_mm=5.95,
        with_bottom_gnd_plane=True,
    )
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": 0.5, "y_mm": 5.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": 9.5, "y_mm": 5.0},
    ]

    # Exact discrete cold resistance & 0D convective thermal resistance
    r0_exact = (9 * dx_m) / (sigma_cu * dy_m * t_cu_m)
    r_th_0d = 1.0 / (2.0 * h_conv * area_m2)

    # 1. Zero-TCR baseline (alpha = 0) on high-k electrically-insulating substrate (low Biot)
    current_a = 8.0
    res_zero = solve_board_voxel_3d_electrothermal(
        board,
        nx=nx,
        ny=ny,
        current_a=current_a,
        h_conv_w_m2k=h_conv,
        t_amb_c=t_amb_c,
        tcr_cu_per_k=0.0,
        k_fr4_xy=50.0,
        k_fr4_z=50.0,
        sigma_cu_s_m=sigma_cu,
        ports=ports,
    )
    assert res_zero["converged"] is True
    assert res_zero["r_cold_ohm"] == pytest.approx(r0_exact, rel=1e-8)
    assert res_zero["r_hot_ohm"] == pytest.approx(r0_exact, rel=1e-8)
    assert res_zero["v_drop_hot_v"] == pytest.approx(res_zero["v_drop_cold_v"], rel=1e-9)

    # 2. Nominal copper TCR (alpha = 0.00393 / K) and elevated TCR (alpha = 0.015 / K)
    for alpha in (0.00393, 0.015):
        p0 = current_a * current_a * r0_exact
        denom = 1.0 - alpha * p0 * r_th_0d
        assert denom > 0.4  # stably below thermal runaway threshold
        dt_ss_0d = (p0 * r_th_0d) / denom
        r_hot_0d = r0_exact / denom

        res_et = solve_board_voxel_3d_electrothermal(
            board,
            nx=nx,
            ny=ny,
            current_a=current_a,
            h_conv_w_m2k=h_conv,
            t_amb_c=t_amb_c,
            tcr_cu_per_k=alpha,
            k_fr4_xy=50.0,
            k_fr4_z=50.0,
            sigma_cu_s_m=sigma_cu,
            max_picard=50,
            tol_t_k=1e-6,
            ports=ports,
        )
        assert res_et["converged"] is True
        assert res_et["kcl_err_rel"] < 1e-10
        assert res_et["energy_err_rel"] < 1e-9
        assert res_et["r_hot_ohm"] > res_et["r_cold_ohm"]
        assert res_et["p_joule_w"] == pytest.approx(current_a * res_et["v_drop_hot_v"], rel=1e-8)
        assert res_et["r_hot_ohm"] == pytest.approx(r_hot_0d, rel=0.02)
        assert (res_et["t_max_c"] - t_amb_c) == pytest.approx(dt_ss_0d, rel=0.04)
