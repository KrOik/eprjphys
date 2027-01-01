"""Analytical benchmarks and unit tests for 3D voxel/AMR FVM solids coupled into 2.5D PCB CSR."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.solvers.collision_3d import BoardSurface3D, Solid3D
from eprjphys.solvers.thermal_3d_voxel import (
    K_ALUMINUM_W_PER_MK,
    K_COPPER_W_PER_MK,
    RHO_CP_ALUMINUM_J_PER_M3K,
    RHO_CP_COPPER_J_PER_M3K,
    AirGapSpec,
    SolidHeatPatch,
    ThermalInterfaceSpec,
    ThermalSolid3DSpec,
    build_parametric_heatsink_solid,
)
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)

pytestmark = pytest.mark.numerical


def _minimal_pcb_specs(
    lx_mm: float = 20.0,
    ly_mm: float = 20.0,
    nx: int = 8,
    ny: int = 8,
    *,
    n_layers: int = 2,
    include_radiation: bool = False,
    h_conv: float = 10.0,
) -> tuple[list[ThermalLayerSpec], np.ndarray, np.ndarray, float, float, ThermalMaterialProps]:
    dx = lx_mm / nx
    dy = ly_mm / ny
    x_coords = (np.arange(nx, dtype=np.float64) + 0.5) * dx
    y_coords = (np.arange(ny, dtype=np.float64) + 0.5) * dy
    layers = [
        ThermalLayerSpec(name="Top", copper_thickness_m=35.0e-6, copper_fill=0.5, z_mm=0.0)
    ]
    if n_layers >= 2:
        layers.append(
            ThermalLayerSpec(name="Bottom", copper_thickness_m=35.0e-6, copper_fill=0.5, z_mm=-1.6)
        )
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=h_conv,
        h_conv_bottom_w_per_m2k=h_conv,
        include_radiation=include_radiation,
    )
    return layers, x_coords, y_coords, dx, dy, mats


def _exact_rect_spreading_resistance(
    lx_m: float,
    ly_m: float,
    t_m: float,
    xc_m: float,
    yc_m: float,
    a_m: float,
    b_m: float,
    k_w_per_mk: float,
    n_terms: int = 60,
) -> float:
    """Exact 3D rectangular spreading resistance (Kennedy / Muzychka-Culham-Yovanovich).

    Isothermal sink on z = t, insulated sides on x=0, lx and y=0, ly,
    uniform heat flux on [xc-a/2, xc+a/2] x [yc-b/2, yc+b/2] at z = 0.
    Returns R_sp = R_total - R_1D [K/W].
    """
    r_sp = 0.0
    # 1D m > 0, n = 0 terms
    for m in range(1, n_terms + 1):
        lam = m * math.pi / lx_m
        s = math.cos(lam * xc_m) * math.sin(0.5 * lam * a_m) / (0.5 * lam * a_m)
        r_sp += (2.0 / (lx_m * ly_m * k_w_per_mk)) * (s * s) * math.tanh(lam * t_m) / lam
    # 1D m = 0, n > 0 terms
    for n in range(1, n_terms + 1):
        del_n = n * math.pi / ly_m
        s = math.cos(del_n * yc_m) * math.sin(0.5 * del_n * b_m) / (0.5 * del_n * b_m)
        r_sp += (2.0 / (lx_m * ly_m * k_w_per_mk)) * (s * s) * math.tanh(del_n * t_m) / del_n
    # 2D m > 0, n > 0 terms
    for m in range(1, n_terms + 1):
        lam = m * math.pi / lx_m
        sm = math.cos(lam * xc_m) * math.sin(0.5 * lam * a_m) / (0.5 * lam * a_m)
        for n in range(1, n_terms + 1):
            del_n = n * math.pi / ly_m
            sn = math.cos(del_n * yc_m) * math.sin(0.5 * del_n * b_m) / (0.5 * del_n * b_m)
            beta = math.hypot(lam, del_n)
            r_sp += (
                (4.0 / (lx_m * ly_m * k_w_per_mk))
                * (sm * sm)
                * (sn * sn)
                * math.tanh(beta * t_m)
                / beta
            )
    return r_sp


def _lee_song_au_spreading_resistance(
    area_src_m2: float,
    area_plate_m2: float,
    t_m: float,
    k_w_per_mk: float,
) -> float:
    """Lee-Song-Au (1995) closed-form average spreading resistance for isothermal sink (Bi -> inf)."""
    r1 = math.sqrt(area_src_m2 / math.pi)
    r2 = math.sqrt(area_plate_m2 / math.pi)
    eps = r1 / r2
    tau = t_m / r2
    lam_c = math.pi + 1.0 / (math.sqrt(math.pi) * eps)
    phi_c = math.tanh(lam_c * tau)
    psi_avg = 0.5 * ((1.0 - eps) ** 1.5) * phi_c
    return psi_avg / (math.sqrt(math.pi) * k_w_per_mk * r1)


def _fourier_slab_1d_theta(z_m: np.ndarray, l_m: float, alpha_m2_per_s: float, t_s: float) -> np.ndarray:
    """Exact 1D Fourier series for a slab initially at theta=1, quenched to theta=0 at z=0 and z=L."""
    theta = np.zeros_like(z_m, dtype=np.float64)
    for k in range(80):
        n = 2 * k + 1
        kn = n * math.pi / l_m
        decay = math.exp(-alpha_m2_per_s * kn * kn * t_s)
        if decay < 1.0e-15:
            break
        theta += (4.0 / (n * math.pi)) * np.sin(kn * z_m) * decay
    return theta


def _make_octagonal_prism_solid3d(
    cx_mm: float,
    cy_mm: float,
    z0_mm: float,
    z1_mm: float,
    radius_mm: float,
    n_sides: int = 12,
) -> Solid3D:
    """Create a closed watertight polygonal prism Solid3D for BVH voxelization testing."""
    angles = np.linspace(0.0, 2.0 * math.pi, n_sides, endpoint=False)
    xs = cx_mm + radius_mm * np.cos(angles)
    ys = cy_mm + radius_mm * np.sin(angles)

    # Vertices: 0..n-1 bottom ring, n..2n-1 top ring, 2n bottom center, 2n+1 top center
    verts = np.zeros((2 * n_sides + 2, 3), dtype=np.float64)
    verts[:n_sides, 0] = xs
    verts[:n_sides, 1] = ys
    verts[:n_sides, 2] = z0_mm
    verts[n_sides : 2 * n_sides, 0] = xs
    verts[n_sides : 2 * n_sides, 1] = ys
    verts[n_sides : 2 * n_sides, 2] = z1_mm
    verts[2 * n_sides] = [cx_mm, cy_mm, z0_mm]
    verts[2 * n_sides + 1] = [cx_mm, cy_mm, z1_mm]

    faces: list[tuple[int, int, int]] = []
    bc, tc = 2 * n_sides, 2 * n_sides + 1
    for i in range(n_sides):
        j = (i + 1) % n_sides
        # Bottom cap (outward normal -Z)
        faces.append((bc, j, i))
        # Top cap (outward normal +Z)
        faces.append((tc, n_sides + i, n_sides + j))
        # Side quad (2 triangles, outward radial normal)
        faces.append((i, j, n_sides + j))
        faces.append((i, n_sides + j, n_sides + i))

    faces_arr = np.asarray(faces, dtype=np.int64)
    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    area_xy = 0.5 * n_sides * radius_mm * radius_mm * math.sin(2.0 * math.pi / n_sides)
    vol = area_xy * (z1_mm - z0_mm)
    return Solid3D(
        solid_id=1,
        vertices=verts,
        faces=faces_arr,
        aabb_min=(float(vmin[0]), float(vmin[1]), float(vmin[2])),
        aabb_max=(float(vmax[0]), float(vmax[1]), float(vmax[2])),
        xy_area_mm2=area_xy,
        signed_volume_mm3=vol,
    )


def test_3d_spreading_resistance_kennedy_lee_song_au_concentric_and_eccentric() -> None:
    """Verify 3D steady-state spreading resistance against Kennedy & Lee-Song-Au within 3%."""
    lx_mm, ly_mm, t_mm = 20.0, 20.0, 6.0
    k_al = 200.0
    power_w = 10.0
    t_sink_c = 25.0
    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(lx_mm, ly_mm, nx=4, ny=4)

    r_1d = (t_mm * 1.0e-3) / (k_al * (lx_mm * 1.0e-3) * (ly_mm * 1.0e-3))

    # Case 1: Concentric 4x4 mm heat source on 20x20x6 mm slab (2-to-1 AMR near source)
    src_box_conc = (8.0, 8.0, 0.0, 12.0, 12.0, 0.5)
    slab_conc = ThermalSolid3DSpec(
        name="slab_conc",
        box_mm=(0.0, 0.0, 0.0, lx_mm, ly_mm, t_mm),
        k_w_per_mk=k_al,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        adiabatic_faces=frozenset({"x_min", "x_max", "y_min", "y_max", "z_min"}),
        fixed_temp_faces={"z_max": t_sink_c},
        heat_patches=(SolidHeatPatch(name="src", power_w=power_w, box_mm=src_box_conc, face="z_min"),),
        voxel_size_mm=(1.0, 1.0, 0.5),
        amr_levels=1,
        amr_refine_boxes_mm=((7.0, 7.0, 0.0, 13.0, 13.0, 1.5),),
    )
    res_conc = solve_thermal_25d(
        layers, x_c, y_c, dx, dy, ambient_temp_c=t_sink_c, materials=mats, solids_3d=(slab_conc,)
    )
    s_res = res_conc.solid_results["slab_conc"]
    # Source-average temperature on z_min contact voxels (add half-cell z drop for surface T)
    on_src = (
        (s_res.centers_mm[:, 2] - 0.5 * s_res.cell_sizes_mm[:, 2] < 1.0e-5)
        & (s_res.centers_mm[:, 0] >= 8.0)
        & (s_res.centers_mm[:, 0] <= 12.0)
        & (s_res.centers_mm[:, 1] >= 8.0)
        & (s_res.centers_mm[:, 1] <= 12.0)
    )
    a_src = s_res.cell_sizes_mm[on_src, 0] * s_res.cell_sizes_mm[on_src, 1]
    dz_src_m = s_res.cell_sizes_mm[on_src, 2] * 1.0e-3
    q_flux = power_w / (4.0e-3 * 4.0e-3)
    t_src_surf_avg = float(
        np.sum((s_res.temperatures_c[on_src] + q_flux * (0.5 * dz_src_m / k_al)) * a_src)
        / np.sum(a_src)
    )
    r_total_num = (t_src_surf_avg - t_sink_c) / power_w
    r_sp_num = r_total_num - r_1d

    r_sp_exact = _exact_rect_spreading_resistance(
        lx_mm * 1.0e-3, ly_mm * 1.0e-3, t_mm * 1.0e-3, 10.0e-3, 10.0e-3, 4.0e-3, 4.0e-3, k_al
    )
    r_sp_lsa = _lee_song_au_spreading_resistance(4.0e-3 * 4.0e-3, 20.0e-3 * 20.0e-3, t_mm * 1.0e-3, k_al)

    assert abs(r_sp_num - r_sp_exact) / r_sp_exact < 0.03
    assert abs(r_sp_num - r_sp_lsa) / r_sp_lsa < 0.03
    assert res_conc.heat_balance_error_w / power_w < 1.0e-6

    # Case 2: Eccentric 4x4 mm heat source centered at (5 mm, 6 mm) with 2-to-1 AMR refinement!
    src_box_ecc = (3.0, 4.0, 0.0, 7.0, 8.0, 0.5)
    slab_ecc = ThermalSolid3DSpec(
        name="slab_ecc_amr",
        box_mm=(0.0, 0.0, 0.0, lx_mm, ly_mm, t_mm),
        k_w_per_mk=k_al,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        adiabatic_faces=frozenset({"x_min", "x_max", "y_min", "y_max", "z_min"}),
        fixed_temp_faces={"z_max": t_sink_c},
        heat_patches=(SolidHeatPatch(name="src_ecc", power_w=power_w, box_mm=src_box_ecc, face="z_min"),),
        voxel_size_mm=(1.0, 1.0, 0.5),
        amr_levels=1,
        amr_refine_boxes_mm=((2.0, 3.0, 0.0, 8.0, 9.0, 1.5),),
    )
    model_ecc = CachedThermalModel.from_specs(
        layers, x_c, y_c, dx, dy, ambient_temp_c=t_sink_c, materials=mats, solids_3d=(slab_ecc,)
    )
    # Verify 2-to-1 AMR produced mixed refinement levels and symmetric SPD matrix.
    assert int(np.max(model_ecc.solid_meshes[0].levels)) == 1
    assert int(np.min(model_ecc.solid_meshes[0].levels)) == 0
    res_ecc = model_ecc.solve_with_joule()
    mat = model_ecc._last_converged_matrix
    assert mat is not None
    asym = float(np.max(np.abs((mat - mat.T).data))) if (mat - mat.T).nnz else 0.0
    assert asym < 1.0e-12

    s_ecc = res_ecc.solid_results["slab_ecc_amr"]
    on_ecc = (
        (s_ecc.centers_mm[:, 2] - 0.5 * s_ecc.cell_sizes_mm[:, 2] < 1.0e-5)
        & (s_ecc.centers_mm[:, 0] >= 3.0)
        & (s_ecc.centers_mm[:, 0] <= 7.0)
        & (s_ecc.centers_mm[:, 1] >= 4.0)
        & (s_ecc.centers_mm[:, 1] <= 8.0)
    )
    a_ecc = s_ecc.cell_sizes_mm[on_ecc, 0] * s_ecc.cell_sizes_mm[on_ecc, 1]
    dz_ecc_m = s_ecc.cell_sizes_mm[on_ecc, 2] * 1.0e-3
    t_ecc_surf_avg = float(
        np.sum((s_ecc.temperatures_c[on_ecc] + q_flux * (0.5 * dz_ecc_m / k_al)) * a_ecc)
        / np.sum(a_ecc)
    )
    r_sp_ecc_num = (t_ecc_surf_avg - t_sink_c) / power_w - r_1d
    r_sp_ecc_exact = _exact_rect_spreading_resistance(
        lx_mm * 1.0e-3, ly_mm * 1.0e-3, t_mm * 1.0e-3, 5.0e-3, 6.0e-3, 4.0e-3, 4.0e-3, k_al
    )
    assert abs(r_sp_ecc_num - r_sp_ecc_exact) / r_sp_ecc_exact < 0.03
    assert r_sp_ecc_num > r_sp_num  # Eccentric source has higher spreading resistance than concentric
    assert res_ecc.heat_balance_error_w / power_w < 1.0e-6


def test_1d_and_3d_rectangular_fin_efficiency_analytical() -> None:
    """Verify 1D single fin and 3D multi-fin heatsink against eta_f = tanh(m*L_c)/(m*L_c) within 2%."""
    t_amb_c = 25.0
    t_base_c = 85.0
    h_conv = 40.0
    k_fin = 160.0
    t_fin_mm = 1.0
    w_fin_mm = 20.0
    l_fin_mm = 25.0

    # Analytical fin efficiency (convecting tip with corrected length L_c = L + t/2)
    p_m = 2.0 * (w_fin_mm + t_fin_mm) * 1.0e-3
    ac_m2 = (w_fin_mm * t_fin_mm) * 1.0e-6
    m_param = math.sqrt(h_conv * p_m / (k_fin * ac_m2))
    l_c_m = (l_fin_mm + 0.5 * t_fin_mm) * 1.0e-3
    eta_analytical = math.tanh(m_param * l_c_m) / (m_param * l_c_m)
    a_fin_m2 = p_m * (l_fin_mm * 1.0e-3) + ac_m2

    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(20.0, 20.0, nx=4, ny=4, h_conv=h_conv)

    # 1D single rectangular fin (base_thickness_mm=0, fixed base temp at z_min)
    fin_1d = build_parametric_heatsink_solid(
        name="fin_1d",
        center_xy_mm=(10.0, 10.0),
        footprint_mm=(t_fin_mm, w_fin_mm),
        base_z_mm=0.0,
        fin_density_per_cm=1.0,
        conductivity_w_per_mk=k_fin,
        fin_height_mm=l_fin_mm,
        base_thickness_mm=0.0,
        fin_thickness_mm=t_fin_mm,
        h_conv_w_per_m2k=h_conv,
        n_z_fin=25,
        n_y=4,
        n_x_per_fin=1,
        fixed_temp_faces={"z_min": t_base_c},
    )
    res_1d = solve_thermal_25d(
        layers, x_c, y_c, dx, dy, ambient_temp_c=t_amb_c, materials=mats, solids_3d=(fin_1d,)
    )
    q_fin_1d = res_1d.solid_results["fin_1d"].convection_heat_w
    eta_1d_num = q_fin_1d / (h_conv * a_fin_m2 * (t_base_c - t_amb_c))
    assert abs(eta_1d_num - eta_analytical) / eta_analytical < 0.02
    assert res_1d.heat_balance_error_w / max(q_fin_1d, 1.0e-12) < 1.0e-6

    # 3D multi-fin heatsink driven by DevicePowerIntent heatsink_fin_* fields
    fin_density = 2.0  # 2 fins/cm on 20 mm footprint -> 4 fins
    board = BoardGeometry(
        name="fin_test",
        stackup=[
            StackupLayer(name="Top", index=1, kind="copper", thickness_m=35.0e-6),
            StackupLayer(name="Core", index=2, kind="dielectric", thickness_m=1.53e-3),
            StackupLayer(name="Bottom", index=3, kind="copper", thickness_m=35.0e-6),
        ],
        components=[
            Component(
                component_id="comp_u1",
                refdes="U1",
                x_mm=10.0,
                y_mm=10.0,
                layer="Top",
                footprint="QFN-16",
            )
        ],
        pads=[Pad(refdes="U1", pin="1", net="GND", layer="Top", x_mm=10.0, y_mm=10.0, width_mm=6.0, height_mm=6.0)],
    )
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=4.0,
                confirmed=True,
                theta_jb_c_per_w=10.0,
                theta_jc_c_per_w=1.0,
                heatsink_fin_density_per_cm=fin_density,
                heatsink_conductivity_w_per_mk=k_fin,
                heatsink_fin_height_mm=l_fin_mm,
            )
        ]
    )
    sources = extract_device_heat_sources_from_board(board, intent=intent)
    assert len(sources) == 1
    src = sources[0]
    assert src.heatsink_fin_density_per_cm == pytest.approx(fin_density)
    assert src.heatsink_conductivity_w_per_mk == pytest.approx(k_fin)
    assert src.heatsink_fin_height_mm == pytest.approx(l_fin_mm)

    # Solve with explicit fin footprint/thickness matching the 3D multi-fin geometry
    src_3d = HeatSourceSpec(
        name=src.name,
        layer="Top",
        region=(10.0, 10.0, 20.0, 20.0),
        power_w=4.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=1.0,
        heatsink_fin_density_per_cm=fin_density,
        heatsink_conductivity_w_per_mk=k_fin,
        heatsink_fin_height_mm=l_fin_mm,
        heatsink_base_thickness_mm=3.0,
        heatsink_fin_thickness_mm=t_fin_mm,
        heatsink_footprint_mm=(20.0, w_fin_mm),
        heatsink_h_conv_w_per_m2k=h_conv,
    )
    model_3d = CachedThermalModel.from_specs(
        layers, x_c, y_c, dx, dy, heat_sources=(src_3d,), ambient_temp_c=t_amb_c, materials=mats
    )
    assert "heatsink_U1" in [m.name for m in model_3d.solid_meshes]
    res_3d = model_3d.solve_with_joule()
    hs_res = res_3d.solid_results["heatsink_U1"]
    # Evaluate fin efficiency on the fin voxels (z > base_thickness=3.0 mm)
    in_base_top = (hs_res.centers_mm[:, 2] > 1.5) & (hs_res.centers_mm[:, 2] < 3.0)
    t_fin_base_avg = float(np.mean(hs_res.temperatures_c[in_base_top]))
    # Compute convective heat leaving only the fin exterior faces
    mesh_hs = model_3d.solid_meshes[0]
    fin_face_mask = mesh_hs.centers_mm[mesh_hs.ext_cell_ids, 2] > 3.0
    t_f_cells = hs_res.temperatures_c[mesh_hs.ext_cell_ids[fin_face_mask]]
    a_f_cells = mesh_hs.ext_area_m2[fin_face_mask]
    r_f_cells = mesh_hs.ext_r_half_m2k_per_w[fin_face_mask]
    h_eff_f = h_conv / (1.0 + r_f_cells * h_conv)
    q_fins_actual = float(np.sum(h_eff_f * a_f_cells * (t_f_cells - t_amb_c)))
    q_fins_ideal = h_conv * float(np.sum(a_f_cells)) * (t_fin_base_avg - t_amb_c)
    eta_3d_num = q_fins_actual / q_fins_ideal
    assert abs(eta_3d_num - eta_analytical) / eta_analytical < 0.02
    assert res_3d.heat_balance_error_w / 4.0 < 1.0e-6


def test_3d_transient_thick_slab_fourier_series() -> None:
    """Verify 3D transient thick-slab conduction against analytical Fourier series within 2%."""
    t_amb_c = 25.0
    t_init_c = 100.0
    lx_mm, ly_mm, lz_mm = 12.0, 12.0, 12.0
    k_val = 20.0
    rho_cp = 2.0e6
    alpha = k_val / rho_cp  # 1e-5 m^2/s

    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(12.0, 12.0, nx=4, ny=4)
    cube = ThermalSolid3DSpec(
        name="thick_cube",
        box_mm=(0.0, 0.0, 0.0, lx_mm, ly_mm, lz_mm),
        k_w_per_mk=k_val,
        rho_cp_j_per_m3k=rho_cp,
        fixed_temp_faces={
            "x_min": t_amb_c,
            "x_max": t_amb_c,
            "y_min": t_amb_c,
            "y_max": t_amb_c,
            "z_min": t_amb_c,
            "z_max": t_amb_c,
        },
        voxel_size_mm=0.75,
    )
    model = CachedThermalModel.from_specs(
        layers, x_c, y_c, dx, dy, ambient_temp_c=t_amb_c, materials=mats, solids_3d=(cube,)
    )
    # Verify non-zero volumetric heat capacity rho*cp*V on every solid voxel
    cap_vec = model._build_node_heat_capacity_j_per_k()
    s_off = model.solid_node_offsets[0]
    n_v = model.solid_meshes[0].n_cells
    expected_v_cap = rho_cp * (lx_mm * ly_mm * lz_mm * 1.0e-9)
    assert np.all(cap_vec[s_off : s_off + n_v] > 0.0)
    assert float(np.sum(cap_vec[s_off : s_off + n_v])) == pytest.approx(expected_v_cap, rel=1.0e-12)

    # Characteristic 3D decay time tau = 1 / (3 * alpha * (pi/L)^2) ~= 0.486 s
    t_end = 0.4
    tr = model.solve_transient(
        duration_s=t_end,
        n_steps=100,
        initial_temp_c=t_init_c,
    )
    s_final = tr.final_result.solid_results["thick_cube"]
    # Exact 3D product of 1D Fourier series evaluated at voxel centers
    th_x = _fourier_slab_1d_theta(s_final.centers_mm[:, 0] * 1.0e-3, lx_mm * 1.0e-3, alpha, t_end)
    th_y = _fourier_slab_1d_theta(s_final.centers_mm[:, 1] * 1.0e-3, ly_mm * 1.0e-3, alpha, t_end)
    th_z = _fourier_slab_1d_theta(s_final.centers_mm[:, 2] * 1.0e-3, lz_mm * 1.0e-3, alpha, t_end)
    t_exact_cells = t_amb_c + (t_init_c - t_amb_c) * (th_x * th_y * th_z)

    peak_exact = float(np.max(t_exact_cells))
    mean_exact = float(np.mean(t_exact_cells))
    assert abs(s_final.peak_temp_c - peak_exact) / (peak_exact - t_amb_c) < 0.02
    assert abs(s_final.mean_temp_c - mean_exact) / (mean_exact - t_amb_c) < 0.02
    assert tr.solid_peak_temps_c["thick_cube"][0] == pytest.approx(t_init_c, abs=1.0e-9)
    assert tr.solid_peak_temps_c["thick_cube"][-1] == pytest.approx(s_final.peak_temp_c, abs=1.0e-9)


def test_global_energy_balance_hybrid_multimaterial_amr_and_air_gap() -> None:
    """Verify |Q_in - Q_out - dE/dt| / Q_in < 1e-6 on multi-material hybrid 2.5D+3D with air gap."""
    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(
        20.0, 20.0, nx=10, ny=10, include_radiation=True, h_conv=12.0
    )

    # Multi-material baseplate: aluminum with embedded copper coin in the center
    nx_s, ny_s, nz_s = 10, 10, 3
    mask = np.ones((nx_s, ny_s, nz_s), dtype=bool)
    k_grid = np.full((nx_s, ny_s, nz_s), K_ALUMINUM_W_PER_MK, dtype=np.float64)
    rcp_grid = np.full((nx_s, ny_s, nz_s), RHO_CP_ALUMINUM_J_PER_M3K, dtype=np.float64)
    k_grid[3:7, 3:7, :] = K_COPPER_W_PER_MK
    rcp_grid[3:7, 3:7, :] = RHO_CP_COPPER_J_PER_M3K

    baseplate = ThermalSolid3DSpec(
        name="al_cu_baseplate",
        voxel_mask=mask,
        x_edges_mm=np.linspace(0.0, 20.0, nx_s + 1),
        y_edges_mm=np.linspace(0.0, 20.0, ny_s + 1),
        z_edges_mm=np.linspace(0.0, 3.0, nz_s + 1),
        k_w_per_mk=k_grid,
        rho_cp_j_per_m3k=rcp_grid,
        attach_layer="Top",
        interface=ThermalInterfaceSpec(t_tim_m=0.2e-3, k_tim_w_per_mk=3.0, r_c1_m2k_per_w=1.0e-5),
    )

    # Enclosure lid separated from baseplate top (z=3.0 mm) by a 1.5 mm stagnant air gap
    enclosure_lid = ThermalSolid3DSpec(
        name="enclosure_lid",
        box_mm=(0.0, 0.0, 4.5, 20.0, 20.0, 6.5),
        k_w_per_mk=50.0,
        rho_cp_j_per_m3k=3.8e6,
        voxel_size_mm=(4.0, 4.0, 1.0),
    )
    gap = AirGapSpec(solid_a="al_cu_baseplate", solid_b="enclosure_lid", max_gap_mm=3.0)

    src = HeatSourceSpec(
        name="U_PWR",
        layer="Top",
        region=(10.0, 10.0, 4.0, 4.0),
        power_w=6.0,
        theta_jb_c_per_w=4.0,
        theta_jc_c_per_w=1.0,
        package_capacitance_j_per_k=0.25,
    )

    model = CachedThermalModel.from_specs(
        layers,
        x_c,
        y_c,
        dx,
        dy,
        heat_sources=(src,),
        ambient_temp_c=25.0,
        materials=mats,
        solids_3d=(baseplate, enclosure_lid),
        air_gaps=(gap,),
    )
    res_ss = model.solve_with_joule()
    assert res_ss.boundary_converged
    assert res_ss.heat_balance_error_w / res_ss.total_power_w < 1.0e-6
    # Enclosure lid must warm up above ambient purely via stagnant-air gap conduction + radiation
    assert res_ss.solid_results["enclosure_lid"].mean_temp_c > 26.0

    # Transient pulse (50 ms) energy balance check at every snapshot
    tr = model.solve_transient(duration_s=0.05, n_steps=5, record_snapshots=True)
    for snap in tr.snapshots:
        assert snap.heat_balance_error_w / snap.total_power_w < 1.0e-6


def test_bvh_voxelization_solid3d_and_surface_area_correction() -> None:
    """Verify Solid3D + BoardSurface3D + TriangleBVH voxelization and area correction."""
    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(20.0, 20.0, nx=10, ny=10)
    board_surf = BoardSurface3D(
        solid_id=0,
        aabb_min=(0.0, 0.0, -1.6),
        aabb_max=(20.0, 20.0, 0.0),
        top_z_mm=0.0,
        bottom_z_mm=-1.6,
        xy_area_mm2=400.0,
    )
    prism = _make_octagonal_prism_solid3d(10.0, 10.0, 0.0, 4.0, radius_mm=5.0, n_sides=12)
    solid_spec = ThermalSolid3DSpec(
        name="emi_can",
        solid_3d=prism,
        k_w_per_mk=50.0,
        rho_cp_j_per_m3k=3.8e6,
        voxel_size_mm=1.0,
        amr_levels=1,
        surface_area_correction=True,
        interface=ThermalInterfaceSpec(t_tim_m=0.1e-3, k_tim_w_per_mk=2.0),
    )
    src = HeatSourceSpec(name="U1", layer="Top", region=(10.0, 10.0, 4.0, 4.0), power_w=3.0)
    res = solve_thermal_25d(
        layers,
        x_c,
        y_c,
        dx,
        dy,
        heat_sources=(src,),
        ambient_temp_c=25.0,
        materials=mats,
        solids_3d=(solid_spec,),
        board_surface_3d=board_surf,
    )
    s_res = res.solid_results["emi_can"]
    # Staircased cylindrical boundary has larger voxel area than true mesh -> area_scale < 1.0
    assert 0.5 <= s_res.surface_area_scale < 1.0
    assert s_res.peak_temp_c > 25.5
    assert res.heat_balance_error_w / 3.0 < 1.0e-6


def test_shared_heatsink_thermal_crosstalk_between_two_packages() -> None:
    """Two adjacent packages bolted to one shared 3D heatsink exhibit measurable thermal cross-talk."""
    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(30.0, 20.0, nx=15, ny=10, h_conv=15.0)
    shared_hs = build_parametric_heatsink_solid(
        name="shared_hs",
        center_xy_mm=(15.0, 10.0),
        footprint_mm=(22.0, 12.0),
        base_z_mm=0.0,
        fin_density_per_cm=2.0,
        conductivity_w_per_mk=200.0,
        fin_height_mm=10.0,
        base_thickness_mm=3.0,
        attach_junctions=("U1", "U2"),
        interface=ThermalInterfaceSpec(t_tim_m=0.1e-3, k_tim_w_per_mk=3.0),
    )

    # Case A: U1=5W, U2=0.01W (nearly unpowered)
    src_u1_on = HeatSourceSpec(
        name="U1", layer="Top", region=(10.0, 10.0, 5.0, 5.0), power_w=5.0, theta_jb_c_per_w=20.0, theta_jc_c_per_w=1.0
    )
    src_u2_idle = HeatSourceSpec(
        name="U2", layer="Top", region=(20.0, 10.0, 5.0, 5.0), power_w=0.01, theta_jb_c_per_w=20.0, theta_jc_c_per_w=1.0
    )
    model_shared = CachedThermalModel.from_specs(
        layers, x_c, y_c, dx, dy, heat_sources=(src_u1_on, src_u2_idle), materials=mats, solids_3d=(shared_hs,)
    )
    res_shared = model_shared.solve_with_joule()

    # Case B: Same packages but independent 0D scalar heatsinks (no shared 3D heatsink cross-talk)
    src_u1_0d = HeatSourceSpec(
        name="U1", layer="Top", region=(10.0, 10.0, 5.0, 5.0), power_w=5.0,
        theta_jb_c_per_w=20.0, theta_jc_c_per_w=1.0, heatsink_rth_c_per_w=5.0,
    )
    src_u2_0d = HeatSourceSpec(
        name="U2", layer="Top", region=(20.0, 10.0, 5.0, 5.0), power_w=0.01,
        theta_jb_c_per_w=20.0, theta_jc_c_per_w=1.0, heatsink_rth_c_per_w=5.0,
    )
    res_0d = solve_thermal_25d(
        layers, x_c, y_c, dx, dy, heat_sources=(src_u1_0d, src_u2_0d), materials=mats
    )

    tj_u2_shared = next(d.junction_temp_c for d in res_shared.device_results if d.refdes == "U2")
    tj_u2_0d = next(d.junction_temp_c for d in res_0d.device_results if d.refdes == "U2")
    assert tj_u2_shared is not None and tj_u2_0d is not None
    # Shared heatsink conducts significant heat from U1 laterally to U2
    assert tj_u2_shared - tj_u2_0d > 3.0

    # Verify reciprocal multi-port thermal resistance matrix (R_12 == R_21 > 0)
    model_shared.compute_device_self_rth_c_per_w()
    rth_mat = model_shared.thermal_resistance_matrix
    assert rth_mat is not None
    assert rth_mat[0, 1] > 1.0
    assert rth_mat[0, 1] == pytest.approx(rth_mat[1, 0], rel=1.0e-6)
    assert res_shared.heat_balance_error_w / 5.01 < 1.0e-6

    # Verify attached package junctions receive non-zero transient capacitance automatically
    cap = model_shared._build_node_heat_capacity_j_per_k()
    for junc in model_shared.junction_specs:
        assert cap[junc.node_idx] > 0.0


def test_backward_compatibility_pure_25d_and_scalar_heatsink_unchanged() -> None:
    """Models without 3D solids or fin fields preserve exact 2.5D behavior and 0D heatsink_rth."""
    layers, x_c, y_c, dx, dy, mats = _minimal_pcb_specs(20.0, 20.0, nx=8, ny=8)
    src = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 4.0, 4.0),
        power_w=2.0,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=2.0,
        heatsink_rth_c_per_w=8.0,
    )
    model = CachedThermalModel.from_specs(
        layers, x_c, y_c, dx, dy, heat_sources=(src,), materials=mats
    )
    assert model.n_solid_voxels == 0
    assert model.solid_meshes == ()
    cap = model._build_node_heat_capacity_j_per_k(use_default_junction_capacitance=False)
    assert cap[model.junction_specs[0].node_idx] == 0.0
    res = model.solve_with_joule()
    assert res.solid_results == {}
    assert res.heat_balance_error_w / 2.0 < 1.0e-6


def _make_closed_box_solid3d(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    name: str = "box",
    solid_id: int = 0,
) -> Solid3D:
    from eprjphys.solvers.collision_3d import _signed_tetrahedral_volume, check_solid_manifold

    verts = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    faces = np.array(
        [
            (0, 2, 1), (0, 3, 2),
            (0, 1, 5), (0, 5, 4),
            (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6),
            (3, 0, 4), (3, 4, 7),
            (4, 5, 6), (4, 6, 7),
        ],
        dtype=np.int64,
    )
    is_mf, _, _ = check_solid_manifold(verts, faces)
    return Solid3D(
        solid_id=solid_id,
        vertices=verts,
        faces=faces,
        aabb_min=(x0, y0, z0),
        aabb_max=(x1, y1, z1),
        xy_area_mm2=(x1 - x0) * (y1 - y0),
        signed_volume_mm3=_signed_tetrahedral_volume(verts, faces),
        name=name,
        is_manifold=is_mf,
    )


def test_vacuum_cold_wall_zero_power_radiation_for_solids_3d_and_voxel_network() -> None:
    """0 W vacuum cold-wall benchmark: both solids_3d and voxel_network converge to T_rad = -270 C."""
    from eprjphys.solvers.thermal_3d_mesh_voxel import Solid3DThermalSpec, SolidMaterialProps
    from eprjphys.solvers.thermal_25d import build_thermal_material_props

    layers, x_c, y_c, dx, dy, _ = _minimal_pcb_specs(20.0, 20.0, nx=4, ny=4, n_layers=1)
    t_amb_c = 25.0
    t_rad_c = -270.0
    mats = build_thermal_material_props(
        ambient_temp_c=t_amb_c,
        convection="vacuum",
        radiation=True,
        emissivity=0.85,
        radiation_sink_temp_c=t_rad_c,
    )
    solid_blk = ThermalSolid3DSpec(
        name="vac_solid",
        box_mm=(0.0, 0.0, 0.0, 10.0, 10.0, 2.0),
        k_w_per_mk=100.0,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        emissivity=0.85,
        voxel_size_mm=(5.0, 5.0, 2.0),
    )
    box_v = _make_closed_box_solid3d(10.0, 10.0, 0.0, 20.0, 20.0, 2.0, name="vac_vox", solid_id=1)
    spec_v = Solid3DThermalSpec(
        solids=(box_v,),
        refdes="V_VAC",
        power_w=0.0,
        material_overrides={
            "vac_vox": SolidMaterialProps(
                "al", k_w_per_mk=100.0, rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K, emissivity=0.85
            )
        },
        target_voxel_mm=5.0,
    )

    res = solve_thermal_25d(
        layers,
        x_c,
        y_c,
        dx,
        dy,
        ambient_temp_c=t_amb_c,
        materials=mats,
        solids_3d=(solid_blk,),
        solid_3d_specs=(spec_v,),
        rad_tol_c=1.0e-5,
        rad_max_iter=40,
    )
    assert res.boundary_converged
    assert res.mean_temp_c == pytest.approx(t_rad_c, abs=1.0e-3)
    assert res.solid_results["vac_solid"].mean_temp_c == pytest.approx(t_rad_c, abs=1.0e-3)
    assert res.solid_results["vac_solid"].peak_temp_c == pytest.approx(t_rad_c, abs=1.0e-3)
    assert len(res.solid_3d_results) == 1
    assert res.solid_3d_results[0].mean_temp_c == pytest.approx(t_rad_c, abs=1.0e-3)
    assert res.solid_3d_results[0].peak_temp_c == pytest.approx(t_rad_c, abs=1.0e-3)
    assert res.heat_balance_error_w < 1.0e-8


def test_powered_stefan_boltzmann_half_voxel_radiation_for_solids_3d_and_voxel_network() -> None:
    """Powered vacuum radiation matches exact Stefan-Boltzmann + half-voxel conduction resistance."""
    from eprjphys.solvers.thermal_3d_mesh_voxel import (
        Solid3DThermalSpec,
        SolidMaterialProps,
        TimInterfaceSpec,
    )
    from eprjphys.solvers.thermal_25d import (
        CELSIUS_TO_KELVIN,
        STEFAN_BOLTZMANN,
        build_thermal_material_props,
    )

    # Single 10x10x4 mm low-k block (k=0.5 W/(m*K)) radiating in vacuum.
    # For solids_3d: insulate sides and z_min so all power leaves through z_max (A = 1e-4 m^2).
    lx_mm, ly_mm, lz_mm = 10.0, 10.0, 4.0
    k_blk = 0.5
    eps = 0.9
    power_w = 0.25
    t_amb_c = 25.0

    layers, x_c, y_c, dx, dy, _ = _minimal_pcb_specs(lx_mm, ly_mm, nx=2, ny=2, n_layers=1)

    for t_rad_c in (-150.0, 150.0):
        mats = build_thermal_material_props(
            ambient_temp_c=t_amb_c,
            convection="vacuum",
            radiation=True,
            emissivity=eps,
            radiation_sink_temp_c=t_rad_c,
        )
        t_rad_k = t_rad_c + CELSIUS_TO_KELVIN

        # 1) solids_3d: single z-voxel, only z_max radiates -> exact T_center = T_surf + q'' * (dz / (2*k))
        area_top_m2 = (lx_mm * 1.0e-3) * (ly_mm * 1.0e-3)
        r_half = (0.5 * lz_mm * 1.0e-3) / k_blk
        t_surf_exact_k = (t_rad_k**4 + power_w / (eps * STEFAN_BOLTZMANN * area_top_m2)) ** 0.25
        t_center_exact_c = (t_surf_exact_k - CELSIUS_TO_KELVIN) + (power_w / area_top_m2) * r_half

        solid_s = ThermalSolid3DSpec(
            name="rad_1d",
            box_mm=(0.0, 0.0, 0.0, lx_mm, ly_mm, lz_mm),
            k_w_per_mk=k_blk,
            rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
            emissivity=eps,
            adiabatic_faces=frozenset({"x_min", "x_max", "y_min", "y_max", "z_min"}),
            heat_patches=(
                SolidHeatPatch(
                    name="src",
                    power_w=power_w,
                    box_mm=(0.0, 0.0, 0.0, lx_mm, ly_mm, lz_mm),
                    face="z_min",
                ),
            ),
            voxel_size_mm=(lx_mm, ly_mm, lz_mm),
        )
        res_s = solve_thermal_25d(
            layers,
            x_c,
            y_c,
            dx,
            dy,
            ambient_temp_c=t_amb_c,
            materials=mats,
            solids_3d=(solid_s,),
            rad_tol_c=1.0e-6,
            rad_max_iter=40,
        )
        assert res_s.boundary_converged
        assert res_s.solid_results["rad_1d"].mean_temp_c == pytest.approx(
            t_center_exact_c, abs=1.0e-3
        )
        assert res_s.solid_results["rad_1d"].radiation_heat_w == pytest.approx(power_w, rel=1.0e-6)
        assert res_s.solid_results["rad_1d"].convection_heat_w == pytest.approx(0.0, abs=1.0e-12)
        assert res_s.heat_balance_error_w < 1.0e-6 * power_w

        # 2) voxel_network (Solid3DThermalSpec): single 10x10x10 mm cube isolated from PCB by
        #    ultra-high TIM resistance so all power radiates from its 5 exposed faces (top + 4 sides).
        cube_mm = 10.0
        box_v = _make_closed_box_solid3d(0.0, 0.0, 0.0, cube_mm, cube_mm, cube_mm, name="rad_cube", solid_id=1)
        spec_v = Solid3DThermalSpec(
            solids=(box_v,),
            refdes="V_RAD",
            power_w=power_w,
            tim=TimInterfaceSpec(thickness_mm=1.0, k_w_per_mk=1.0e-9, contact_resistance_k_per_w=1.0e9),
            material_overrides={
                "rad_cube": SolidMaterialProps(
                    "lowk", k_w_per_mk=k_blk, rho_cp_j_per_m3k=2.0e6, emissivity=eps
                )
            },
            target_voxel_mm=cube_mm,
        )
        res_v = solve_thermal_25d(
            layers,
            x_c,
            y_c,
            dx,
            dy,
            ambient_temp_c=t_amb_c,
            materials=mats,
            solid_3d_specs=(spec_v,),
            rad_tol_c=1.0e-6,
            rad_max_iter=40,
        )
        assert res_v.boundary_converged
        assert len(res_v.solid_3d_results) == 1
        # 5 identical exposed faces of area (10mm)^2 and half-voxel thickness 5mm
        area_5_m2 = 5.0 * (cube_mm * 1.0e-3) ** 2
        r_half_cube = (0.5 * cube_mm * 1.0e-3) / k_blk
        t_surf_cube_k = (t_rad_k**4 + power_w / (eps * STEFAN_BOLTZMANN * area_5_m2)) ** 0.25
        t_center_cube_c = (t_surf_cube_k - CELSIUS_TO_KELVIN) + (power_w / area_5_m2) * r_half_cube
        assert res_v.solid_3d_results[0].mean_temp_c == pytest.approx(t_center_cube_c, abs=2.0e-2)
        assert res_v.solid_3d_results[0].heat_to_ambient_w == pytest.approx(power_w, rel=1.0e-3)
        assert res_v.heat_balance_error_w < 1.0e-6 * power_w

