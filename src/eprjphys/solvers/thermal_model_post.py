"""Post-solve device, solid, heat-balance, and hotspot assembly for CachedThermalModel."""

from __future__ import annotations

import sys
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix, diags

from eprjphys.solvers.thermal_3d_voxel import Solid3DThermalResult
from eprjphys.solvers.thermal_convection import _extract_thermal_hotspots
from eprjphys.solvers.thermal_specs import DeviceThermalResult, Thermal25DResult


def assemble_thermal_result(
    self: Any,
    *,
    mat_csr: csr_matrix,
    sec_final: np.ndarray,
    jac: np.ndarray,
    clamp_ids: list[int],
    free: np.ndarray,
    amb: float,
    d_rad: float,
    delta_t_flat: np.ndarray,
    temp_c: np.ndarray,
    port_p: np.ndarray,
    p_scale: float,
    power_map_w: np.ndarray,
    joule_power_map_w: np.ndarray | None,
    n_junc: int,
    total_power_w: float,
    q_b_final: np.ndarray,
    face_convection_heat_w: float,
    face_radiation_heat_w: float,
    edge_heat_w: float,
    pkg_heat_solved: np.ndarray,
    hs: tuple[np.ndarray, np.ndarray],
    films: tuple[np.ndarray, np.ndarray],
    solid_conv_heat_w: float,
    solid_rad_heat_w: float,
    per_solid_conv_w: list[float],
    per_solid_rad_w: list[float],
    per_group_conv_w: dict[tuple[int, int], float],
    per_group_rad_w: dict[tuple[int, int], float],
    rad_iters: int,
    residual_norm: float,
    solver_used: str,
    boundary_ok: bool,
    top_n_hotspots: int | None,
    _cap_over_dt: np.ndarray | None,
    _prev_delta_t: np.ndarray | None,
    rhs_eff: np.ndarray,
) -> Thermal25DResult:
    """Assemble Thermal25DResult from solved temperature delta vector and boundary fluxes."""
    face_heat_w = face_convection_heat_w + face_radiation_heat_w
    h_conv_top_last, h_conv_bot_last = hs
    h_eff_top_last, h_tot_bot_last = films
    # Keep the public multi-port thermal resistance a frozen SECANT response,
    # not the incremental conductance of the Newton tangent.
    matrix_solved: csr_matrix | None = None
    if _cap_over_dt is None:
        facade = sys.modules.get("eprjphys.solvers.thermal_25d")
        diags_fn = getattr(facade, "diags", diags) if facade is not None else diags
        mat_csr_solved = (
            mat_csr + diags_fn(sec_final - jac, format="csr")
            if np.any(sec_final != jac)
            else mat_csr
        )
        matrix_solved = mat_csr_solved[free][:, free] if clamp_ids else mat_csr_solved
    temp_c = amb + delta_t_flat[:self.n_grid].reshape(temp_c.shape)
    junc_temp_c = np.array(
        [amb + delta_t_flat[junc.node_idx] for junc in self.junction_specs],
        dtype=np.float64,
    )
    top_node_temp_c = np.array(
        [
            amb + delta_t_flat[junc.top_node_idx if junc.top_node_idx is not None else junc.node_idx]
            for junc in self.junction_specs
        ],
        dtype=np.float64,
    )
    out_power_map_w = power_map_w.copy()
    out_power_flat = out_power_map_w.ravel()
    device_results: list[DeviceThermalResult] = []

    for k, junc in enumerate(self.junction_specs):
        t_j = float(junc_temp_c[k])
        t_top = float(top_node_temp_c[k])
        eff_j_p = float(port_p[k])
        q_epad: float | None = None
        q_leads: float | None = None
        q_balls_in: float | None = None
        q_balls_out: float | None = None
        if junc.board_branches:
            heat_to_board_w = 0.0
            for br in junc.board_branches:
                t_src = self.ambient_temp_c + float(delta_t_flat[br.src_node_idx])
                t_b_br = self.ambient_temp_c + delta_t_flat[br.contact_nodes]
                q_br_cells = br.g_cells * (t_src - t_b_br)
                np.add.at(out_power_flat, br.cell_ids, q_br_cells)
                q_br_tot = float(np.sum(q_br_cells))
                heat_to_board_w += q_br_tot
                if br.branch_kind == "epad":
                    q_epad = (q_epad or 0.0) + q_br_tot
                elif br.branch_kind == "leads":
                    q_leads = (q_leads or 0.0) + q_br_tot
                elif br.branch_kind == "bga_inner":
                    q_balls_in = (q_balls_in or 0.0) + q_br_tot
                elif br.branch_kind == "bga_outer":
                    q_balls_out = (q_balls_out or 0.0) + q_br_tot
            contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
            t_b_cells = self.ambient_temp_c + delta_t_flat[contacts]
            t_board_eff = float(np.sum(junc.cell_weights * t_b_cells))
        else:
            contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
            t_b_cells = self.ambient_temp_c + delta_t_flat[contacts]
            t_board_eff = float(np.sum(junc.cell_weights * t_b_cells))
            q_cells = junc.g_cells * (t_j - t_b_cells)
            np.add.at(out_power_flat, junc.cell_ids, q_cells)
            heat_to_board_w = float(np.sum(q_cells))
        if junc.node_idx in self.junction_solid_branches:
            s_nodes, s_conds = self.junction_solid_branches[junc.node_idx]
            t_solid_c = self.ambient_temp_c + delta_t_flat[s_nodes]
            heat_to_top_w = float(np.sum(s_conds * (t_top - t_solid_c)))
        else:
            heat_to_top_w = float(pkg_heat_solved[k])
        case_top_temp_c = float(t_top) if junc.top_node_idx is not None else None
        ratio = heat_to_board_w / eff_j_p if eff_j_p > 0.0 else 1.0
        margin_c = (junc.tj_max_c - t_j) if junc.tj_max_c is not None else None
        over_temp = bool(junc.tj_max_c is not None and t_j > junc.tj_max_c)
        eb_rel_err = (
            abs(eff_j_p - (heat_to_board_w + heat_to_top_w)) / eff_j_p
            if eff_j_p > 0.0
            else 0.0
        )
        psi_jt_imp = (
            (t_j - case_top_temp_c) / eff_j_p
            if (case_top_temp_c is not None and eff_j_p > 0.0)
            else None
        )
        psi_jb_imp = (t_j - t_board_eff) / eff_j_p if eff_j_p > 0.0 else None
        device_results.append(
            DeviceThermalResult(
                refdes=junc.refdes,
                layer=junc.layer,
                power_w=eff_j_p,
                board_temp_c=t_board_eff,
                junction_temp_c=t_j,
                tj_max_c=junc.tj_max_c,
                margin_c=margin_c,
                over_temp=over_temp,
                heat_to_board_w=heat_to_board_w,
                heat_to_top_w=heat_to_top_w,
                heat_to_board_ratio=ratio,
                model_kind="2r",
                case_top_temp_c=case_top_temp_c,
                heat_to_epad_w=q_epad,
                heat_to_leads_w=q_leads,
                heat_to_balls_inner_w=q_balls_in,
                heat_to_balls_outer_w=q_balls_out,
                psi_jt_implied_c_per_w=psi_jt_imp,
                psi_jb_implied_c_per_w=psi_jb_imp,
                psi_jt_spec_c_per_w=junc.psi_jt_spec_c_per_w,
                psi_jb_spec_c_per_w=junc.psi_jb_spec_c_per_w,
                energy_balance_rel_err=eb_rel_err,
                network_topology=junc.network_topology,
            )
        )

    for s_idx, surf in enumerate(self.surface_specs):
        eff_s_p = float(port_p[n_junc + s_idx])
        contact_t = self.ambient_temp_c + delta_t_flat[surf.contact_nodes]
        t_board_eff = float(np.sum(surf.cell_weights * contact_t))
        # No junction node exists. Neither a case limit nor theta_JA from
        # a reference board permits comparing a pad temperature with Tj,max.
        device_results.append(
            DeviceThermalResult(
                refdes=surf.refdes,
                layer=surf.layer,
                power_w=eff_s_p,
                board_temp_c=t_board_eff,
                junction_temp_c=None,
                tj_max_c=surf.tj_max_c,
                margin_c=None,
                over_temp=False,
                heat_to_board_w=eff_s_p,
                heat_to_top_w=0.0,
                heat_to_board_ratio=1.0,
                model_kind="surface",
                energy_balance_rel_err=0.0,
                network_topology="surface",
            )
        )

    solid_fixed_bc_heat_w = 0.0
    per_solid_fixed_w = np.zeros(len(self.solid_meshes), dtype=np.float64)
    if self.solid_fixed_nodes.size:
        t_fix_nodes_c = self.ambient_temp_c + delta_t_flat[self.solid_fixed_nodes]
        q_fix_f = self.solid_fixed_g * (t_fix_nodes_c - self.solid_fixed_temp_c)
        solid_fixed_bc_heat_w = float(np.sum(q_fix_f))
        np.add.at(per_solid_fixed_w, self.solid_fixed_solid_idx, q_fix_f)

    n_surf = len(self.surface_specs)
    solid_results: dict[str, Solid3DThermalResult] = {}
    group_port_idx_map = {
        (s_i, g_i): n_junc + n_surf + p_off
        for p_off, (s_i, g_i, _rec) in enumerate(self._solid_group_ports)
    }
    for s_idx, (mesh_s, s_off) in enumerate(
        zip(self.solid_meshes, self.solid_node_offsets, strict=True)
    ):
        if mesh_s.group_records:
            for g_i, rec in enumerate(mesh_s.group_records):
                v_nodes = s_off + rec.local_cell_ids
                v_temps = self.ambient_temp_c + delta_t_flat[v_nodes]
                v_vols = mesh_s.volumes_m3[rec.local_cell_ids]
                v_tot = float(np.sum(v_vols))
                v_peak = float(np.max(v_temps))
                v_mean = (
                    float(np.sum(v_temps * v_vols) / v_tot)
                    if v_tot > 0.0
                    else float(np.mean(v_temps))
                )
                v_min = float(np.min(v_temps))
                v_cap = float(np.sum(mesh_s.rho_cp_j_per_m3k[rec.local_cell_ids] * v_vols))
                die_peak = (
                    float(np.max(self.ambient_temp_c + delta_t_flat[s_off + rec.local_die_cell_ids]))
                    if rec.local_die_cell_ids.size > 0
                    else None
                )
                port_idx = group_port_idx_map.get((s_idx, g_i))
                eff_v_p = float(port_p[port_idx]) if port_idx is not None else 0.0
                c_rec = self.solid_group_contacts.get((s_idx, g_i))
                if c_rec is not None and c_rec[0].size > 0:
                    c_vox, c_pcb, c_g, c_area, c_layer = c_rec
                    pcb_t = self.ambient_temp_c + delta_t_flat[c_pcb]
                    vox_t = self.ambient_temp_c + delta_t_flat[c_vox]
                    a_sum = float(np.sum(c_area))
                    t_pcb_eff = float(np.sum(c_area * pcb_t) / max(a_sum, 1.0e-30))
                    q_to_board = float(np.sum(c_g * (vox_t - pcb_t)))
                    contact_area_mm2 = a_sum * 1.0e6
                    dev_layer = c_layer
                else:
                    t_pcb_eff = v_mean
                    q_to_board = 0.0
                    contact_area_mm2 = 0.0
                    dev_layer = rec.layer
                q_conv_g = float(per_group_conv_w.get((s_idx, g_i), 0.0))
                q_rad_g = float(per_group_rad_w.get((s_idx, g_i), 0.0))
                q_to_amb = q_conv_g + q_rad_g
                t_j_rep = die_peak if die_peak is not None else v_peak
                margin_c = (rec.tj_max_c - t_j_rep) if rec.tj_max_c is not None else None
                over_temp = bool(rec.tj_max_c is not None and t_j_rep > rec.tj_max_c)
                ratio = q_to_board / eff_v_p if eff_v_p > 0.0 else 0.0
                solid_results[rec.refdes] = Solid3DThermalResult(
                    name=rec.refdes,
                    node_ids=v_nodes,
                    centers_mm=mesh_s.centers_mm[rec.local_cell_ids],
                    cell_sizes_mm=mesh_s.sizes_mm[rec.local_cell_ids],
                    temperatures_c=v_temps,
                    peak_temp_c=v_peak,
                    mean_temp_c=v_mean,
                    min_temp_c=v_min,
                    total_volume_m3=v_tot,
                    heat_capacity_j_per_k=v_cap,
                    power_in_w=eff_v_p,
                    convection_heat_w=q_conv_g,
                    radiation_heat_w=q_rad_g,
                    fixed_bc_heat_w=0.0,
                    surface_area_scale=mesh_s.surface_area_scale,
                    refdes=rec.refdes,
                    solid_names=rec.solid_names,
                    voxel_count=int(v_nodes.size),
                    die_peak_temp_c=die_peak,
                    pcb_contact_temp_c=t_pcb_eff if c_rec is not None and c_rec[0].size > 0 else None,
                    pcb_contact_area_mm2=contact_area_mm2,
                    exterior_area_mm2=rec.exterior_area_mm2,
                    heat_to_board_w=q_to_board,
                    heat_to_ambient_w=q_to_amb,
                    warnings=rec.warnings,
                )
                if port_idx is not None:
                    device_results.append(
                        DeviceThermalResult(
                            refdes=rec.refdes,
                            layer=dev_layer,
                            power_w=eff_v_p,
                            board_temp_c=t_pcb_eff,
                            junction_temp_c=t_j_rep,
                            tj_max_c=rec.tj_max_c,
                            margin_c=margin_c,
                            over_temp=over_temp,
                            heat_to_board_w=q_to_board,
                            heat_to_top_w=q_to_amb,
                            heat_to_board_ratio=ratio,
                            model_kind="3d_voxel",
                        )
                    )
            continue

        s_node_ids = np.arange(s_off, s_off + mesh_s.n_cells, dtype=np.int32)
        s_temps = self.ambient_temp_c + delta_t_flat[s_node_ids]
        v_tot = float(np.sum(mesh_s.volumes_m3))
        s_mean = (
            float(np.sum(s_temps * mesh_s.volumes_m3) / v_tot)
            if v_tot > 0.0
            else float(np.mean(s_temps))
        )
        s_cap = float(np.sum(mesh_s.rho_cp_j_per_m3k * mesh_s.volumes_m3))
        s_pin = float(np.sum(mesh_s.patch_rhs_w)) * p_scale
        solid_results[mesh_s.name] = Solid3DThermalResult(
            name=mesh_s.name,
            node_ids=s_node_ids,
            centers_mm=mesh_s.centers_mm,
            cell_sizes_mm=mesh_s.sizes_mm,
            temperatures_c=s_temps,
            peak_temp_c=float(np.max(s_temps)),
            mean_temp_c=s_mean,
            min_temp_c=float(np.min(s_temps)),
            total_volume_m3=v_tot,
            heat_capacity_j_per_k=s_cap,
            power_in_w=s_pin,
            convection_heat_w=float(per_solid_conv_w[s_idx]),
            radiation_heat_w=float(per_solid_rad_w[s_idx]),
            fixed_bc_heat_w=float(per_solid_fixed_w[s_idx]),
            surface_area_scale=mesh_s.surface_area_scale,
        )

    device_results.sort(key=lambda d: d.refdes)

    if _cap_over_dt is None:
        self.thermal_resistance_matrix = None
        self._last_converged_matrix = matrix_solved
        self._last_converged_free = free
        self._last_converged_clamped = bool(clamp_ids)
        self._single_port_w = (
            float(port_p[0])
            if (
                len(self.port_refs) == 1
                and not clamp_ids
                and joule_power_map_w is None
                and self.chassis_rhs is None
                and self.board_sink_rhs is None
                and d_rad == 0.0
            )
            else 0.0
        )
    self._last_delta_t_flat = delta_t_flat
    if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
        on_b = self.board_area_fraction > 0.0
        ht_min = float(np.min(np.broadcast_to(h_eff_top_last, (self.ny, self.nx))[on_b]))
        hb_min = float(np.min(np.broadcast_to(h_tot_bot_last, (self.ny, self.nx))[on_b]))
    else:
        ht_min = float(np.min(h_eff_top_last))
        hb_min = float(np.min(h_tot_bot_last))
    self._last_min_h_eff_w_per_m2k = max(min(ht_min, hb_min), 1.0e-3)

    temp_rise_c = temp_c - self.ambient_temp_c
    peak_map = temp_c
    if len(self.sec_all_nodes):
        peak_map = temp_c.copy()
        np.maximum.at(
            peak_map.reshape(self.n_layers, -1),
            (self.sec_all_layers, self.sec_all_cells),
            self.ambient_temp_c + delta_t_flat[self.sec_all_nodes],
        )
    if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
        on_board = self.board_area_fraction > 0.0
        peak_temp_c = float(np.max(peak_map[:, on_board]))
    else:
        peak_temp_c = float(np.max(peak_map))
    peak_temp_rise_c = peak_temp_c - self.ambient_temp_c
    if self.board_area_fraction is not None and float(self.board_area_fraction.sum()) > 0.0:
        w_mean = self.board_area_fraction[None, :, :]
        mean_temp_c = float(np.sum(temp_c * w_mean) / (self.n_layers * float(w_mean.sum())))
    else:
        mean_temp_c = float(np.mean(temp_c))

    eff_top_n = self.top_n_hotspots if top_n_hotspots is None else int(top_n_hotspots)
    hotspots = _extract_thermal_hotspots(
        layer_names=self.layer_names,
        x_coords_mm=self.x_coords_mm,
        y_coords_mm=self.y_coords_mm,
        dx_mm=self.dx_mm,
        dy_mm=self.dy_mm,
        temperature_c=peak_map,
        ambient_temp_c=self.ambient_temp_c,
        power_map_w=out_power_map_w,
        top_n=eff_top_n,
        min_separation_mm=self.min_hotspot_separation_mm,
        board_area_fraction=self.board_area_fraction,
    )

    # Solid results and 3D voxel device results were assembled above.

    board_sink_heat_w = (
        float(
            np.sum(
                self.board_sink_diag * delta_t_flat
                - (self.board_sink_rhs if self.board_sink_rhs is not None else 0.0)
            )
        )
        if self.board_sink_diag is not None
        else 0.0
    )
    chassis_heat_w = (
        float(
            np.sum(
                self.chassis_diag * delta_t_flat
                - (self.chassis_rhs if self.chassis_rhs is not None else 0.0)
            )
        )
        if self.chassis_diag is not None
        else 0.0
    )
    top_package_heat_w = float(np.sum(pkg_heat_solved))
    ambient_heat_w = (
        face_heat_w
        + edge_heat_w
        + board_sink_heat_w
        + top_package_heat_w
        + solid_conv_heat_w
        + solid_rad_heat_w
    )
    storage_heat_w = (
        float(np.sum(_cap_over_dt * (delta_t_flat - _prev_delta_t)))
        if (_cap_over_dt is not None and _prev_delta_t is not None)
        else 0.0
    )
    if self.board_area_fraction is not None and float(self.board_area_fraction.sum()) > 0.0:
        w_h = self.board_area_fraction
        w_h_sum = float(w_h.sum())
        mean_h_top = float(
            np.sum(np.broadcast_to(h_conv_top_last, (self.ny, self.nx)) * w_h) / w_h_sum
        )
        mean_h_bot = float(
            np.sum(np.broadcast_to(h_conv_bot_last, (self.ny, self.nx)) * w_h) / w_h_sum
        )
    else:
        mean_h_top = float(np.mean(h_conv_top_last))
        mean_h_bot = float(np.mean(h_conv_bot_last))
    if clamp_ids:
        clamp_residual = rhs_eff + jac * delta_t_flat - q_b_final - mat_csr @ delta_t_flat
        removed = [float(clamp_residual[ids].sum()) for ids in clamp_ids]
    else:
        removed = []
    return Thermal25DResult(
        ambient_heat_w=ambient_heat_w,
        peak_map_c=peak_map if peak_map is not temp_c else None,
        face_convection_heat_w=face_convection_heat_w,
        face_radiation_heat_w=face_radiation_heat_w,
        edge_heat_w=edge_heat_w,
        board_sink_heat_w=board_sink_heat_w,
        chassis_heat_w=chassis_heat_w,
        top_package_heat_w=top_package_heat_w,
        storage_heat_w=storage_heat_w,
        mean_h_conv_top_w_per_m2k=mean_h_top,
        mean_h_conv_bottom_w_per_m2k=mean_h_bot,
        clamp_heat_w=removed,
        heat_balance_error_w=abs(
            ambient_heat_w
            + chassis_heat_w
            + solid_fixed_bc_heat_w
            + sum(removed)
            + storage_heat_w
            - total_power_w
        ),
        boundary_converged=boundary_ok,
        layer_names=self.layer_names,
        layer_z_mm=self.layer_z_mm,
        x_coords_mm=self.x_coords_mm,
        y_coords_mm=self.y_coords_mm,
        dx_mm=self.dx_mm,
        dy_mm=self.dy_mm,
        ambient_temp_c=self.ambient_temp_c,
        temperature_c=temp_c,
        temp_rise_c=temp_rise_c,
        power_map_w=out_power_map_w,
        total_power_w=total_power_w,
        peak_temp_c=peak_temp_c,
        peak_temp_rise_c=peak_temp_rise_c,
        mean_temp_c=mean_temp_c,
        hotspots=hotspots,
        solver_used=solver_used,
        residual_norm=residual_norm,
        radiation_iterations=rad_iters,
        device_results=device_results,
        solid_results=solid_results,
        solid_convection_heat_w=solid_conv_heat_w,
        solid_radiation_heat_w=solid_rad_heat_w,
        solid_fixed_bc_heat_w=solid_fixed_bc_heat_w,
        solid_3d_warnings=self.solid_3d_warnings,
    )
