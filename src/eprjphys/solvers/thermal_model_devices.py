"""Device node registration and 3D solid / boundary coupling stages for CachedThermalModel."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Literal

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from eprjphys.solvers.collision_3d import BoardSurface3D
from eprjphys.solvers.mesh_geometry import terminal_to_mask, to_polygon_geom
from eprjphys.solvers.thermal_3d_voxel import (
    AirGapSpec,
    Solid3DThermalSpec,
    VoxelSolidMesh,
    build_air_gap_couplings,
    build_solid_junction_couplings,
    build_solid_pcb_couplings,
)
from eprjphys.solvers.thermal_board_extract import _infer_region_area_m2
from eprjphys.solvers.thermal_contact_overlap import (
    _coerce_contact_region,
    _region_overlap_areas_mm2,
    _region_overlap_weights,
    _SurfaceDeviceSpec,
)
from eprjphys.solvers.thermal_convection import _contact_intersection_areas
from eprjphys.solvers.thermal_specs import (
    BoardHeatSinkSpec,
    ChassisContactSpec,
    HeatSourceSpec,
    InterconnectConfig,
    ThermalMaterialProps,
    compute_bga_ball_resistance_c_per_w,
    compute_lead_resistance_c_per_w,
    compute_solder_resistance_c_per_w,
)
from eprjphys.solvers.thermal_waveforms import _BoardBranchCoupling, _JunctionNodeSpec


def register_heat_sources_and_devices(
    *,
    heat_sources: Sequence[HeatSourceSpec],
    x_arr: np.ndarray,
    y_arr: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    nx: int,
    ny: int,
    cell_area_m2: float,
    layer_idx: dict[str, int],
    node_id: np.ndarray,
    a_board: np.ndarray | None,
    foil: dict[int, Any],
    mats: ThermalMaterialProps,
    explicitly_attached_juncs: set[str],
    effective_3d_specs: list[Solid3DThermalSpec],
    voxel_refdes_map: dict[str, int],
    device_power_map_w: np.ndarray,
    junction_specs: list[_JunctionNodeSpec],
    surface_specs: list[_SurfaceDeviceSpec],
    junction_footprints_mm: dict[str, tuple[float, float, float, float]],
    n_grid: int,
) -> tuple[int, dict[int, int], int]:
    """Register 2R/multi-node junction specs and surface heat sources on the 2.5D grid."""
    next_node = n_grid
    foil_rel_start: dict[int, int] = {}
    n_foil_sec = 0
    for i, graph in foil.items():
        foil_rel_start[i] = n_foil_sec
        n_foil_sec += len(graph.secondary_cells)

    def _rasterize_contact(
        geom: Any,
        layer_i: int,
        clip_mask: np.ndarray | None,
        uniform_area: bool,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        w_arr = _region_overlap_weights(geom, x_arr, y_arr, dx_mm, dy_mm, clip_mask)
        hr, hc = np.nonzero(w_arr > 0.0)
        if len(hr) == 0:
            return None
        c_ids = node_id[layer_i, hr, hc]
        c_weights = w_arr[hr, hc]
        c_nodes = c_ids
        if layer_i in foil and isinstance(geom, BaseGeometry):
            graph = foil[layer_i]
            split_ids = node_id[layer_i].ravel()[graph.secondary_cells]
            selected = np.flatnonzero(np.isin(split_ids, c_ids))
            if selected.size:
                pos = np.searchsorted(c_ids, split_ids[selected])
                secondary = _contact_intersection_areas(graph.secondary_parts[selected], geom)
                total = np.zeros(len(c_ids))
                if uniform_area:
                    total[:] = c_weights * geom.area
                else:
                    total[pos] = _contact_intersection_areas(
                        graph.primary_parts[selected], geom
                    )
                    np.add.at(total, pos, secondary)
                hits = (secondary > 0) & (total[pos] > 0.0)
                if np.any(hits):
                    shares = c_weights[pos[hits]] * secondary[hits] / total[pos[hits]]
                    np.subtract.at(c_weights, pos[hits], shares)
                    np.maximum(c_weights, 0.0, out=c_weights)
                    # Tag secondary foil nodes with negative indices until package nodes finish.
                    sec_tags = -(1 + foil_rel_start[layer_i] + selected[hits])
                    c_nodes = np.r_[c_ids, sec_tags]
                    c_ids = np.r_[c_ids, split_ids[selected[hits]]]
                    c_weights = np.r_[c_weights, shares]
                    w_sum = float(c_weights.sum())
                    if w_sum > 0.0:
                        c_weights /= w_sum
        return c_ids, c_nodes, c_weights

    def _geom_area_mm2(geom: Any, n_cells_fallback: int) -> float:
        if isinstance(geom, BaseGeometry):
            return max(float(geom.area), 1.0e-6)
        if isinstance(geom, tuple) and len(geom) == 4:
            return max(float(geom[2]) * float(geom[3]), 1.0e-6)
        return max(float(n_cells_fallback) * dx_mm * dy_mm, 1.0e-6)

    for src in heat_sources:
        if src.name in voxel_refdes_map:
            s_i = voxel_refdes_map[src.name]
            cur = effective_3d_specs[s_i]
            eff_p = float(src.power_w) if (cur.power_w == 0.0 and src.power_w > 0.0) else cur.power_w
            effective_3d_specs[s_i] = replace(
                cur,
                power_w=eff_p,
                tj_max_c=cur.tj_max_c if cur.tj_max_c is not None else src.tj_max_c,
                is_powered=True,
            )
            continue
        if src.layer not in layer_idx:
            raise ValueError(
                f"HeatSourceSpec {src.name!r} references unknown layer {src.layer!r}."
            )
        if src.power_w < 0.0:
            raise ValueError(f"HeatSourceSpec {src.name!r} power_w must be non-negative.")
        if src.tj_max_c is not None and (
            not math.isfinite(float(src.tj_max_c)) or float(src.tj_max_c) <= 0.0
        ):
            raise ValueError(f"HeatSourceSpec {src.name!r} tj_max_c must be positive finite.")
        if src.power_w == 0.0:
            continue
        l_i = layer_idx[src.layer]
        clip_mask = None if src.contact_clipped_to_board else a_board

        # Determine whether to build a compact multi-node interconnect network (<= 4 nodes)
        # or honor legacy JEDEC 2R footprint coupling (jesd51_footprint_coupling=True).
        use_multi_node = (
            src.theta_jb_c_per_w is not None
            and not src.jesd51_footprint_coupling
            and (
                (
                    src.pad_groups is not None
                    and src.pad_groups.package_kind in {"epad_leads", "bga", "leaded"}
                )
                or (src.epad_region is not None and src.contact_wkb_hex is not None)
                or (src.epad_region is not None and src.interconnect is not None)
            )
        )

        case_emissivity: float | None = None
        if src.case_emissivity is not None:
            case_emissivity = float(src.case_emissivity)
            if not math.isfinite(case_emissivity) or not (0.0 <= case_emissivity <= 1.0):
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} case_emissivity must be finite and in [0, 1]."
                )

        if src.theta_jb_c_per_w is not None:
            theta_jb = float(src.theta_jb_c_per_w)
            if theta_jb <= 0.0 or not math.isfinite(theta_jb):
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} theta_jb_c_per_w must be positive finite."
                )
            theta_jc = float(src.theta_jc_c_per_w) if src.theta_jc_c_per_w is not None else None
            if theta_jc is not None and (theta_jc < 0.0 or not math.isfinite(theta_jc)):
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} theta_jc_c_per_w must be non-negative finite."
                )
            hs_rth = (
                float(src.heatsink_rth_c_per_w)
                if src.heatsink_rth_c_per_w is not None
                else None
            )
            if hs_rth is not None and (hs_rth < 0.0 or not math.isfinite(hs_rth)):
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} heatsink_rth_c_per_w must be "
                    "non-negative finite."
                )
            if theta_jc is not None and hs_rth is not None and (theta_jc + hs_rth) <= 0.0:
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} theta_jc_c_per_w + heatsink_rth_c_per_w "
                    "must be positive."
                )

            if use_multi_node:
                cfg = src.interconnect or InterconnectConfig()
                pg = src.pad_groups
                j_node_idx = next_node
                next_node += 1
                extra_nodes: list[int] = []
                internal_edges: list[tuple[int, int, float]] = []
                board_branches: list[_BoardBranchCoupling] = []

                # Allocate explicit case-top node C_top when a finite positive R_jc_top exists
                # and heatsink_rth is not an ideal 0 K/W short to ambient.
                top_node_idx: int | None = None
                if (
                    theta_jc is not None
                    and theta_jc > 0.0
                    and (hs_rth is None or hs_rth > 0.0)
                ):
                    top_node_idx = next_node
                    next_node += 1
                    extra_nodes.append(top_node_idx)
                    internal_edges.append((j_node_idx, top_node_idx, 1.0 / theta_jc))

                pkg_kind = pg.package_kind if pg is not None else "epad_leads"
                topology: Literal["legacy_2r", "epad_leads", "bga", "leaded"] = "epad_leads"

                if pkg_kind == "bga" and pg is not None:
                    topology = "bga"
                    inner_geom = (
                        shapely.from_wkb(pg.bga_inner_wkb_hex)
                        if pg.bga_inner_wkb_hex is not None
                        else None
                    )
                    outer_geom = (
                        shapely.from_wkb(pg.bga_outer_wkb_hex)
                        if pg.bga_outer_wkb_hex is not None
                        else None
                    )
                    r_pad_mm = (
                        float(cfg.bga_pad_radius_mm)
                        if cfg.bga_pad_radius_mm is not None
                        else (
                            pg.bga_mean_pad_radius_mm
                            if pg.bga_mean_pad_radius_mm > 0.0
                            else 0.15
                        )
                    )
                    r_ball = compute_bga_ball_resistance_c_per_w(
                        ball_height_mm=cfg.bga_ball_height_mm,
                        pad_radius_mm=r_pad_mm,
                        mid_radius_mm=cfg.bga_mid_radius_mm,
                        solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                        void_fraction=cfg.void_fraction,
                        min_effective_fraction=cfg.min_effective_solder_fraction,
                    )
                    r_ball_nom = compute_bga_ball_resistance_c_per_w(
                        ball_height_mm=cfg.bga_ball_height_mm,
                        pad_radius_mm=r_pad_mm,
                        mid_radius_mm=cfg.bga_mid_radius_mm,
                        solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                        void_fraction=0.0,
                        min_effective_fraction=cfg.min_effective_solder_fraction,
                    )
                    n_in = max(int(pg.bga_inner_count), 1)
                    n_out = max(int(pg.bga_outer_count), 0)
                    if (
                        src.theta_jc_bottom_c_per_w is not None
                        and float(src.theta_jc_bottom_c_per_w) > 0.0
                    ):
                        r_j_sub = float(src.theta_jc_bottom_c_per_w)
                    else:
                        r_j_sub = max(theta_jb - r_ball_nom / float(n_in), 0.25 * theta_jb)
                    r_spread = (
                        float(cfg.bga_substrate_r_spread_c_per_w)
                        if (
                            cfg.bga_substrate_r_spread_c_per_w is not None
                            and float(cfg.bga_substrate_r_spread_c_per_w) > 0.0
                        )
                        else max(0.5 * theta_jb, 2.0)
                    )
                    s_inner_idx = next_node
                    next_node += 1
                    extra_nodes.append(s_inner_idx)
                    internal_edges.append((j_node_idx, s_inner_idx, 1.0 / r_j_sub))
                    if inner_geom is not None:
                        rast_in = _rasterize_contact(
                            inner_geom, l_i, clip_mask, src.uniform_component_area
                        )
                        if rast_in is not None:
                            c_ids_i, c_nodes_i, c_w_i = rast_in
                            g_in = float(n_in) / r_ball
                            board_branches.append(
                                _BoardBranchCoupling(
                                    branch_kind="bga_inner",
                                    src_node_idx=s_inner_idx,
                                    cell_ids=c_ids_i,
                                    contact_nodes=c_nodes_i,
                                    cell_weights=c_w_i,
                                    g_cells=g_in * c_w_i,
                                )
                            )
                    if outer_geom is not None and n_out > 0:
                        rast_out = _rasterize_contact(
                            outer_geom, l_i, clip_mask, src.uniform_component_area
                        )
                        if rast_out is not None:
                            s_outer_idx = next_node
                            next_node += 1
                            extra_nodes.append(s_outer_idx)
                            internal_edges.append((s_inner_idx, s_outer_idx, 1.0 / r_spread))
                            c_ids_o, c_nodes_o, c_w_o = rast_out
                            g_out = float(n_out) / r_ball
                            board_branches.append(
                                _BoardBranchCoupling(
                                    branch_kind="bga_outer",
                                    src_node_idx=s_outer_idx,
                                    cell_ids=c_ids_o,
                                    contact_nodes=c_nodes_o,
                                    cell_weights=c_w_o,
                                    g_cells=g_out * c_w_o,
                                )
                            )

                elif pkg_kind == "leaded" and pg is not None:
                    topology = "leaded"
                    n_leads = max(int(pg.lead_count), 1)
                    lead_style_use: Literal["gull_wing", "j_lead", "qfn"] = (
                        "gull_wing" if cfg.lead_style == "auto" else cfg.lead_style
                    )
                    pad_area_single = (
                        pg.lead_area_mm2 / float(n_leads) if pg.lead_area_mm2 > 0.0 else None
                    )
                    r_lead_single = (
                        float(cfg.r_lead_per_pin_c_per_w)
                        if cfg.r_lead_per_pin_c_per_w is not None
                        else compute_lead_resistance_c_per_w(
                            lead_style=lead_style_use,
                            leadframe_alloy=cfg.leadframe_alloy,
                            leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                            lead_length_mm=cfg.lead_length_mm,
                            lead_width_mm=cfg.lead_width_mm,
                            lead_thickness_mm=cfg.lead_thickness_mm,
                            pad_area_mm2=pad_area_single,
                            solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                            solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                            solder_standoff_mm=cfg.solder_standoff_mm,
                            void_fraction=cfg.void_fraction,
                            min_effective_fraction=cfg.min_effective_solder_fraction,
                        )
                    )
                    r_lead_nom = (
                        float(cfg.r_lead_per_pin_c_per_w)
                        if cfg.r_lead_per_pin_c_per_w is not None
                        else compute_lead_resistance_c_per_w(
                            lead_style=lead_style_use,
                            leadframe_alloy=cfg.leadframe_alloy,
                            leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                            lead_length_mm=cfg.lead_length_mm,
                            lead_width_mm=cfg.lead_width_mm,
                            lead_thickness_mm=cfg.lead_thickness_mm,
                            pad_area_mm2=pad_area_single,
                            solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                            solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                            solder_standoff_mm=cfg.solder_standoff_mm,
                            void_fraction=0.0,
                            min_effective_fraction=cfg.min_effective_solder_fraction,
                        )
                    )
                    if cfg.r_j_to_leads_internal_c_per_w is not None:
                        r_j_leads = float(cfg.r_j_to_leads_internal_c_per_w)
                    else:
                        r_j_leads = max(theta_jb - r_lead_nom / float(n_leads), 0.2 * theta_jb)
                    if r_j_leads > 0.0:
                        p_leads_idx = next_node
                        next_node += 1
                        extra_nodes.append(p_leads_idx)
                        internal_edges.append((j_node_idx, p_leads_idx, 1.0 / r_j_leads))
                    else:
                        p_leads_idx = j_node_idx

                    # Couple each lead pad individually to its actual copper island when available.
                    lead_cids_list: list[np.ndarray] = []
                    lead_cnodes_list: list[np.ndarray] = []
                    lead_g_list: list[np.ndarray] = []
                    if pg.lead_pad_wkbs:
                        g_pin = 1.0 / r_lead_single
                        for wkb in pg.lead_pad_wkbs:
                            rast_p = _rasterize_contact(
                                shapely.from_wkb(wkb), l_i, clip_mask, src.uniform_component_area
                            )
                            if rast_p is not None:
                                c_i, c_n, c_w = rast_p
                                lead_cids_list.append(c_i)
                                lead_cnodes_list.append(c_n)
                                lead_g_list.append(g_pin * c_w)
                    elif pg.lead_wkb_hex is not None:
                        rast_l = _rasterize_contact(
                            shapely.from_wkb(pg.lead_wkb_hex),
                            l_i,
                            clip_mask,
                            src.uniform_component_area,
                        )
                        if rast_l is not None:
                            c_i, c_n, c_w = rast_l
                            lead_cids_list.append(c_i)
                            lead_cnodes_list.append(c_n)
                            lead_g_list.append((float(n_leads) / r_lead_single) * c_w)
                    if lead_g_list:
                        c_ids_l = np.concatenate(lead_cids_list)
                        c_nodes_l = np.concatenate(lead_cnodes_list)
                        g_l = np.concatenate(lead_g_list)
                        g_sum = float(np.sum(g_l))
                        board_branches.append(
                            _BoardBranchCoupling(
                                branch_kind="leads",
                                src_node_idx=p_leads_idx,
                                cell_ids=c_ids_l,
                                contact_nodes=c_nodes_l,
                                cell_weights=g_l / g_sum if g_sum > 0.0 else g_l,
                                g_cells=g_l,
                            )
                        )

                else:
                    # EPAD + peripheral leads topology (keeps epad_region separate from contact_wkb_hex).
                    topology = "epad_leads"
                    if pg is not None and pg.epad_wkb_hex is not None:
                        epad_geom: Any = shapely.from_wkb(pg.epad_wkb_hex)
                        epad_area_mm2 = pg.epad_area_mm2
                    elif src.epad_region is not None:
                        epad_geom = (
                            to_polygon_geom(src.epad_region)
                            if not isinstance(src.epad_region, BaseGeometry)
                            else src.epad_region
                        )
                        epad_area_mm2 = float(epad_geom.area)
                    else:
                        epad_geom = None
                        epad_area_mm2 = 0.0

                    lead_geom: BaseGeometry | None = None
                    lead_pad_wkbs: tuple[str, ...] = ()
                    if pg is not None and pg.lead_wkb_hex is not None:
                        lead_geom = shapely.from_wkb(pg.lead_wkb_hex)
                        lead_count = max(int(pg.lead_count), 1)
                        lead_area_mm2 = pg.lead_area_mm2
                        lead_pad_wkbs = pg.lead_pad_wkbs
                    elif src.contact_wkb_hex is not None and epad_geom is not None:
                        full_contact = shapely.from_wkb(src.contact_wkb_hex)
                        diff_geom = full_contact.difference(epad_geom)
                        if diff_geom.area > 1.0e-6:
                            lead_geom = diff_geom
                            lead_area_mm2 = float(diff_geom.area)
                            lead_count = (
                                len(diff_geom.geoms)
                                if hasattr(diff_geom, "geoms")
                                else 1
                            )
                        else:
                            lead_count = 0
                            lead_area_mm2 = 0.0
                    else:
                        lead_count = 0
                        lead_area_mm2 = 0.0

                    if epad_geom is not None:
                        rast_ep = _rasterize_contact(
                            epad_geom, l_i, clip_mask, src.uniform_component_area
                        )
                        if rast_ep is not None:
                            c_ids_ep, c_nodes_ep, c_w_ep = rast_ep
                            ep_area = (
                                epad_area_mm2
                                if epad_area_mm2 > 0.0
                                else _geom_area_mm2(epad_geom, len(c_ids_ep))
                            )
                            r_solder_ep = compute_solder_resistance_c_per_w(
                                ep_area,
                                standoff_mm=cfg.solder_standoff_mm,
                                solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                stencil_coverage=cfg.stencil_coverage,
                                void_fraction=cfg.void_fraction,
                                via_wick_fraction=cfg.via_wick_fraction,
                                min_effective_fraction=cfg.min_effective_solder_fraction,
                            )
                            r_solder_nom = compute_solder_resistance_c_per_w(
                                ep_area,
                                standoff_mm=cfg.solder_standoff_mm,
                                solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                stencil_coverage=cfg.stencil_coverage,
                                void_fraction=0.0,
                                via_wick_fraction=0.0,
                                min_effective_fraction=cfg.min_effective_solder_fraction,
                            )
                            if cfg.r_epad_branch_c_per_w is not None:
                                r_tot_ep = float(cfg.r_epad_branch_c_per_w)
                                if r_tot_ep <= 0.0:
                                    raise ValueError("r_epad_branch_c_per_w must be positive.")
                                # When an explicit EPAD branch resistance is given, preserve exact
                                # series sum R_j_epad + R_solder = r_epad_branch_c_per_w at nominal
                                # solder, while letting void/wick perturbations shift R_solder.
                                if r_solder_nom < r_tot_ep:
                                    r_j_ep = r_tot_ep - r_solder_nom
                                    r_sol_use = r_solder_ep
                                else:
                                    r_j_ep = 0.0
                                    r_sol_use = r_tot_ep * (r_solder_ep / r_solder_nom)
                            elif (
                                src.theta_jc_bottom_c_per_w is not None
                                and float(src.theta_jc_bottom_c_per_w) > 0.0
                            ):
                                r_j_ep = float(src.theta_jc_bottom_c_per_w)
                                r_sol_use = r_solder_ep
                            else:
                                r_j_ep = max(theta_jb - r_solder_nom, 0.2 * theta_jb)
                                r_sol_use = r_solder_ep

                            if r_j_ep > 0.0:
                                p_epad_idx = next_node
                                next_node += 1
                                extra_nodes.append(p_epad_idx)
                                internal_edges.append((j_node_idx, p_epad_idx, 1.0 / r_j_ep))
                            else:
                                p_epad_idx = j_node_idx
                            g_ep_solder = 1.0 / r_sol_use
                            board_branches.append(
                                _BoardBranchCoupling(
                                    branch_kind="epad",
                                    src_node_idx=p_epad_idx,
                                    cell_ids=c_ids_ep,
                                    contact_nodes=c_nodes_ep,
                                    cell_weights=c_w_ep,
                                    g_cells=g_ep_solder * c_w_ep,
                                )
                            )

                    if lead_geom is not None and lead_count > 0:
                        lead_style_ep: Literal["gull_wing", "j_lead", "qfn"] = (
                            "qfn" if cfg.lead_style == "auto" else cfg.lead_style
                        )
                        pad_area_l = (
                            lead_area_mm2 / float(lead_count) if lead_area_mm2 > 0.0 else None
                        )
                        r_lead_pin = (
                            float(cfg.r_lead_per_pin_c_per_w)
                            if cfg.r_lead_per_pin_c_per_w is not None
                            else compute_lead_resistance_c_per_w(
                                lead_style=lead_style_ep,
                                leadframe_alloy=cfg.leadframe_alloy,
                                leadframe_k_w_per_mk=cfg.leadframe_k_w_per_mk,
                                lead_length_mm=cfg.lead_length_mm,
                                lead_width_mm=cfg.lead_width_mm,
                                lead_thickness_mm=cfg.lead_thickness_mm,
                                pad_area_mm2=pad_area_l,
                                solder_fillet_rth_c_per_w=cfg.solder_fillet_rth_c_per_w,
                                solder_k_w_per_mk=cfg.solder_k_w_per_mk,
                                solder_standoff_mm=cfg.solder_standoff_mm,
                                void_fraction=cfg.void_fraction,
                                min_effective_fraction=cfg.min_effective_solder_fraction,
                            )
                        )
                        r_j_leads_ep = (
                            float(cfg.r_j_to_leads_internal_c_per_w)
                            if cfg.r_j_to_leads_internal_c_per_w is not None
                            else max(4.0 * theta_jb, 25.0)
                        )
                        # Keep total extra internal nodes <= 3 (total <= 4 including J).
                        if r_j_leads_ep > 0.0 and len(extra_nodes) < 3:
                            p_leads_idx = next_node
                            next_node += 1
                            extra_nodes.append(p_leads_idx)
                            internal_edges.append((j_node_idx, p_leads_idx, 1.0 / r_j_leads_ep))
                            g_leads_tot = float(lead_count) / r_lead_pin
                        else:
                            p_leads_idx = j_node_idx
                            g_leads_tot = 1.0 / (
                                r_j_leads_ep + r_lead_pin / float(lead_count)
                            )
                        lead_cids_ep: list[np.ndarray] = []
                        lead_cnodes_ep: list[np.ndarray] = []
                        lead_g_ep: list[np.ndarray] = []
                        if lead_pad_wkbs:
                            g_per_pad = g_leads_tot / float(len(lead_pad_wkbs))
                            for wkb in lead_pad_wkbs:
                                rast_p = _rasterize_contact(
                                    shapely.from_wkb(wkb),
                                    l_i,
                                    clip_mask,
                                    src.uniform_component_area,
                                )
                                if rast_p is not None:
                                    c_i, c_n, c_w = rast_p
                                    lead_cids_ep.append(c_i)
                                    lead_cnodes_ep.append(c_n)
                                    lead_g_ep.append(g_per_pad * c_w)
                        else:
                            rast_l = _rasterize_contact(
                                lead_geom, l_i, clip_mask, src.uniform_component_area
                            )
                            if rast_l is not None:
                                c_i, c_n, c_w = rast_l
                                lead_cids_ep.append(c_i)
                                lead_cnodes_ep.append(c_n)
                                lead_g_ep.append(g_leads_tot * c_w)
                        if lead_g_ep:
                            c_ids_l = np.concatenate(lead_cids_ep)
                            c_nodes_l = np.concatenate(lead_cnodes_ep)
                            g_l = np.concatenate(lead_g_ep)
                            g_sum = float(np.sum(g_l))
                            board_branches.append(
                                _BoardBranchCoupling(
                                    branch_kind="leads",
                                    src_node_idx=p_leads_idx,
                                    cell_ids=c_ids_l,
                                    contact_nodes=c_nodes_l,
                                    cell_weights=g_l / g_sum if g_sum > 0.0 else g_l,
                                    g_cells=g_l,
                                )
                            )

                if not board_branches:
                    # Fallback to legacy contact if multi-node geometries did not overlap grid.
                    next_node = j_node_idx
                    use_multi_node = False
                else:
                    all_cids = np.concatenate([b.cell_ids for b in board_branches])
                    all_cnodes = np.concatenate([b.contact_nodes for b in board_branches])
                    all_g = np.concatenate([b.g_cells for b in board_branches])
                    g_tot_all = float(np.sum(all_g))
                    all_w = all_g / g_tot_all if g_tot_all > 0.0 else np.full(len(all_cids), 1.0 / len(all_cids))
                    if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0:
                        body_area_m2 = float(src.body_area_mm2) * 1.0e-6
                    else:
                        body_mask = terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
                        n_body_cells = int(np.count_nonzero(body_mask)) or len(all_cids)
                        body_area_m2 = _infer_region_area_m2(
                            src.region, n_body_cells, cell_area_m2
                        )
                    case_len_m = math.sqrt(body_area_m2)
                    if mats.convection_orientation != "vertical":
                        case_len_m /= 4.0
                    junction_specs.append(
                        _JunctionNodeSpec(
                            refdes=src.name,
                            layer=src.layer,
                            layer_idx=l_i,
                            node_idx=j_node_idx,
                            power_w=float(src.power_w),
                            theta_jb_c_per_w=theta_jb,
                            theta_jc_c_per_w=theta_jc,
                            heatsink_rth_c_per_w=hs_rth,
                            tj_max_c=float(src.tj_max_c) if src.tj_max_c is not None else None,
                            body_area_m2=body_area_m2,
                            cell_ids=all_cids,
                            cell_weights=all_w,
                            g_jb=1.0 / theta_jb,
                            g_cells=all_g,
                            contact_nodes=all_cnodes,
                            case_char_length_m=case_len_m,
                            network_topology=topology,
                            top_node_idx=top_node_idx,
                            internal_node_indices=tuple(extra_nodes),
                            internal_edges=tuple(internal_edges),
                            board_branches=tuple(board_branches),
                            psi_jt_spec_c_per_w=src.psi_jt_c_per_w,
                            psi_jb_spec_c_per_w=src.psi_jb_c_per_w,
                        )
                    )
                    continue

            # Legacy 2R footprint coupling (jesd51_footprint_coupling=True or simple 2R spec).
            if src.jesd51_footprint_coupling and src.contact_wkb_hex is not None:
                contact = shapely.from_wkb(src.contact_wkb_hex)
            elif src.epad_region is not None:
                contact = src.epad_region
            elif src.contact_wkb_hex is not None:
                contact = shapely.from_wkb(src.contact_wkb_hex)
            else:
                contact = src.region
            rast = _rasterize_contact(contact, l_i, clip_mask, src.uniform_component_area)
            if rast is None:
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                )
            cell_ids, contact_nodes, cell_weights = rast
            n_cells = len(cell_ids)

            if src.body_area_mm2 is not None and float(src.body_area_mm2) > 0.0:
                body_area_m2 = float(src.body_area_mm2) * 1.0e-6
            else:
                if src.epad_region is not None:
                    body_mask = terminal_to_mask(src.region, x_arr, y_arr, dx_mm, dy_mm)
                    n_body_cells = int(np.count_nonzero(body_mask)) or n_cells
                else:
                    n_body_cells = n_cells
                body_area_m2 = _infer_region_area_m2(src.region, n_body_cells, cell_area_m2)

            g_jb = 1.0 / theta_jb
            g_cells = g_jb * cell_weights
            # Equivalent square package. Natural convection uses height or A/P.
            case_len_m = math.sqrt(body_area_m2)
            if mats.convection_orientation != "vertical":
                case_len_m /= 4.0
            j_node_idx = next_node
            next_node += 1
            if isinstance(src.region, tuple) and len(src.region) == 4:
                junction_footprints_mm[src.name] = (
                    float(src.region[0]),
                    float(src.region[1]),
                    float(src.region[2]),
                    float(src.region[3]),
                )
            elif isinstance(src.region, BaseGeometry):
                b0, b1, b2, b3 = src.region.bounds
                junction_footprints_mm[src.name] = (
                    0.5 * (b0 + b2),
                    0.5 * (b1 + b3),
                    max(b2 - b0, dx_mm),
                    max(b3 - b1, dy_mm),
                )
            else:
                hit_r, hit_c = np.divmod(cell_ids % (ny * nx), nx)
                x_min_h, x_max_h = float(x_arr[hit_c].min()), float(x_arr[hit_c].max())
                y_min_h, y_max_h = float(y_arr[hit_r].min()), float(y_arr[hit_r].max())
                junction_footprints_mm[src.name] = (
                    0.5 * (x_min_h + x_max_h),
                    0.5 * (y_min_h + y_max_h),
                    (x_max_h - x_min_h) + dx_mm,
                    (y_max_h - y_min_h) + dy_mm,
                )
            junction_specs.append(
                _JunctionNodeSpec(
                    refdes=src.name,
                    layer=src.layer,
                    layer_idx=l_i,
                    node_idx=j_node_idx,
                    power_w=float(src.power_w),
                    theta_jb_c_per_w=theta_jb,
                    theta_jc_c_per_w=theta_jc,
                    heatsink_rth_c_per_w=hs_rth,
                    tj_max_c=float(src.tj_max_c) if src.tj_max_c is not None else None,
                    body_area_m2=body_area_m2,
                    cell_ids=cell_ids,
                    cell_weights=cell_weights,
                    g_jb=g_jb,
                    g_cells=g_cells,
                    contact_nodes=contact_nodes,
                    case_char_length_m=case_len_m,
                    case_emissivity=case_emissivity,
                    package_capacitance_j_per_k=(
                        float(src.package_capacitance_j_per_k)
                        if src.package_capacitance_j_per_k is not None
                        else None
                    ),
                    solid_attached=src.name in explicitly_attached_juncs,
                    psi_jt_spec_c_per_w=src.psi_jt_c_per_w,
                    psi_jb_spec_c_per_w=src.psi_jb_c_per_w,
                    package_family=src.package_family,
                )
            )
        else:
            contact = src.epad_region if src.epad_region is not None else src.region
            if src.contact_wkb_hex is not None:
                contact = shapely.from_wkb(src.contact_wkb_hex)
            rast = _rasterize_contact(contact, l_i, clip_mask, src.uniform_component_area)
            if rast is None:
                raise ValueError(
                    f"HeatSourceSpec {src.name!r} on layer {src.layer!r} does not overlap grid."
                )
            cell_ids, contact_nodes, cell_weights = rast
            np.add.at(device_power_map_w.ravel(), cell_ids, float(src.power_w) * cell_weights)
            surface_specs.append(
                _SurfaceDeviceSpec(
                    refdes=src.name,
                    layer=src.layer,
                    layer_idx=l_i,
                    power_w=float(src.power_w),
                    theta_ja_c_per_w=(
                        float(src.theta_ja_c_per_w)
                        if src.theta_ja_c_per_w is not None
                        else None
                    ),
                    tj_max_c=float(src.tj_max_c) if src.tj_max_c is not None else None,
                    cell_ids=cell_ids,
                    contact_nodes=contact_nodes,
                    cell_weights=cell_weights,
                )
            )
    return next_node, foil_rel_start, n_foil_sec


def assemble_solid_and_boundary_couplings(
    *,
    solid_meshes_list: list[VoxelSolidMesh],
    solid_node_offsets_list: list[int],
    air_gaps: Sequence[AirGapSpec],
    board_sinks: Sequence[BoardHeatSinkSpec],
    chassis_contacts: Sequence[ChassisContactSpec],
    board_surface_3d: BoardSurface3D | None,
    ambient_temp_c: float,
    x_arr: np.ndarray,
    y_arr: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    nx: int,
    ny: int,
    n_layers: int,
    n_total: int,
    cell_area_m2: float,
    layer_idx: dict[str, int],
    layer_names: list[str],
    layer_z_mm: np.ndarray,
    node_id: np.ndarray,
    a_board: np.ndarray | None,
    foil: dict[int, Any],
    fragment_start: dict[int, int],
    sec_frac_by_layer: dict[int, np.ndarray],
    junction_specs: list[_JunctionNodeSpec],
    junction_footprints_mm: dict[str, tuple[float, float, float, float]],
    edge_u_parts: list[np.ndarray],
    edge_v_parts: list[np.ndarray],
    edge_g_parts: list[np.ndarray],
) -> dict[str, Any]:
    """Assemble 3D voxel solid couplings, external convection areas, board sinks, and chassis contacts."""
    # Assemble all 3D voxel solids (parametric/explicit ThermalSolid3DSpec and
    # ingested STEP/OBJ Solid3DThermalSpec clusters) into the same global CSR graph.
    solid_ext_nodes_parts: list[np.ndarray] = []
    solid_ext_area_parts: list[np.ndarray] = []
    solid_ext_orient_parts: list[np.ndarray] = []
    solid_ext_rhalf_parts: list[np.ndarray] = []
    solid_ext_eps_parts: list[np.ndarray] = []
    solid_ext_hov_parts: list[np.ndarray] = []
    solid_ext_sidx_parts: list[np.ndarray] = []
    solid_ext_gidx_parts: list[np.ndarray] = []

    solid_fix_nodes_parts: list[np.ndarray] = []
    solid_fix_g_parts: list[np.ndarray] = []
    solid_fix_t_parts: list[np.ndarray] = []
    solid_fix_sidx_parts: list[np.ndarray] = []

    solid_patch_rhs_w: np.ndarray | None = None
    solid_heat_cap_j_per_k: np.ndarray | None = None
    junction_solid_branches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    solid_group_contacts: dict[
        tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]
    ] = {}
    solid_top_covered_m2 = np.zeros((ny, nx), dtype=np.float64)
    solid_bot_covered_m2 = np.zeros((ny, nx), dtype=np.float64)

    if solid_meshes_list:
        solid_patch_rhs_w = np.zeros(n_total, dtype=np.float64)
        solid_heat_cap_j_per_k = np.zeros(n_total, dtype=np.float64)
        meshes_by_name: dict[str, tuple[VoxelSolidMesh, int]] = {}
        per_solid_contact_masks: list[tuple[np.ndarray, np.ndarray]] = []
        for s_idx, (mesh_s, s_off) in enumerate(
            zip(solid_meshes_list, solid_node_offsets_list, strict=True)
        ):
            meshes_by_name[mesh_s.name] = (mesh_s, s_off)
            if mesh_s.edge_u.size:
                edge_u_parts.append(mesh_s.edge_u.astype(np.int64) + s_off)
                edge_v_parts.append(mesh_s.edge_v.astype(np.int64) + s_off)
                edge_g_parts.append(mesh_s.edge_g)
            solid_patch_rhs_w[s_off : s_off + mesh_s.n_cells] = mesh_s.patch_rhs_w
            solid_heat_cap_j_per_k[s_off : s_off + mesh_s.n_cells] = (
                mesh_s.rho_cp_j_per_m3k * mesh_s.volumes_m3
            )

            # Couple 3D solid to 2.5D PCB layer cells and cut-cell foil islands.
            grp_contact_raw: dict[int, dict[str, Any]] | None = (
                {} if mesh_s.group_records else None
            )
            cu_pcb, cv_pcb, cg_pcb, cov_m2, tgt_li, pcb_contact_mask = (
                build_solid_pcb_couplings(
                    mesh_s,
                    s_off,
                    layer_names=layer_names,
                    layer_z_mm=layer_z_mm,
                    x_coords_mm=x_arr,
                    y_coords_mm=y_arr,
                    dx_mm=dx_mm,
                    dy_mm=dy_mm,
                    node_id_grid=node_id,
                    board_area_fraction=a_board,
                    foil=foil,
                    fragment_start=fragment_start,
                    board_surface_3d=board_surface_3d,
                    group_contact_out=grp_contact_raw,
                )
            )
            if cu_pcb.size:
                edge_u_parts.append(cu_pcb.astype(np.int64))
                edge_v_parts.append(cv_pcb.astype(np.int64))
                edge_g_parts.append(cg_pcb)
                if tgt_li == 0:
                    solid_top_covered_m2 += cov_m2
                elif tgt_li == n_layers - 1:
                    solid_bot_covered_m2 += cov_m2
            if grp_contact_raw:
                for grp_i, gc in grp_contact_raw.items():
                    solid_group_contacts[(s_idx, grp_i)] = (
                        np.asarray(gc["vox"], dtype=np.int32),
                        np.asarray(gc["pcb"], dtype=np.int32),
                        np.asarray(gc["g"], dtype=np.float64),
                        np.asarray(gc["area"], dtype=np.float64),
                        str(gc["layer"]),
                    )

            # Couple 3D solid to attached 2R junction nodes (e.g. shared or parametric heatsink).
            cu_j, cv_j, cg_j, j_branches, j_contact_mask = build_solid_junction_couplings(
                mesh_s,
                s_off,
                junction_specs=junction_specs,
                junction_footprints_mm=junction_footprints_mm,
            )
            if cu_j.size:
                edge_u_parts.append(cu_j.astype(np.int64))
                edge_v_parts.append(cv_j.astype(np.int64))
                edge_g_parts.append(cg_j)
                for j_nid, (sn_arr, sg_arr) in j_branches.items():
                    if j_nid in junction_solid_branches:
                        prev_n, prev_g = junction_solid_branches[j_nid]
                        junction_solid_branches[j_nid] = (
                            np.concatenate((prev_n, sn_arr)),
                            np.concatenate((prev_g, sg_arr)),
                        )
                    else:
                        junction_solid_branches[j_nid] = (sn_arr, sg_arr)

            per_solid_contact_masks.append((pcb_contact_mask, j_contact_mask))

            if mesh_s.fixed_cell_ids.size:
                solid_fix_nodes_parts.append(
                    mesh_s.fixed_cell_ids.astype(np.int32) + s_off
                )
                solid_fix_g_parts.append(mesh_s.fixed_g_w_per_k)
                solid_fix_t_parts.append(mesh_s.fixed_temp_c)
                solid_fix_sidx_parts.append(
                    np.full(mesh_s.fixed_cell_ids.size, s_idx, dtype=np.int32)
                )

        solid_gap_masks: dict[str, np.ndarray] = {}
        if air_gaps:
            (
                gu_ag,
                gv_ag,
                gg_ag,
                solid_gap_masks,
                board_top_gap_cov,
                board_bot_gap_cov,
            ) = build_air_gap_couplings(
                air_gaps,
                meshes_by_name,
                ambient_temp_c=float(ambient_temp_c),
                layer_names=layer_names,
                layer_z_mm=layer_z_mm,
                x_coords_mm=x_arr,
                y_coords_mm=y_arr,
                dx_mm=dx_mm,
                dy_mm=dy_mm,
                node_id_grid=node_id,
                board_area_fraction=a_board,
                board_surface_3d=board_surface_3d,
                return_masks=True,
            )
            if gu_ag.size:
                edge_u_parts.append(gu_ag.astype(np.int64))
                edge_v_parts.append(gv_ag.astype(np.int64))
                edge_g_parts.append(gg_ag)
            if board_top_gap_cov is not None:
                solid_top_covered_m2 += board_top_gap_cov
            if board_bot_gap_cov is not None:
                solid_bot_covered_m2 += board_bot_gap_cov

        # Mask all contact and air-gap-facing exterior faces before ambient convection/radiation.
        for s_idx, (mesh_s, s_off) in enumerate(
            zip(solid_meshes_list, solid_node_offsets_list, strict=True)
        ):
            pcb_contact_mask, j_contact_mask = per_solid_contact_masks[s_idx]
            gap_mask = solid_gap_masks.get(mesh_s.name)
            keep_ext = ~(pcb_contact_mask | j_contact_mask)
            if gap_mask is not None and gap_mask.size == keep_ext.size:
                keep_ext = keep_ext & (~gap_mask)
            if np.any(keep_ext):
                n_keep = int(np.count_nonzero(keep_ext))
                solid_ext_nodes_parts.append(
                    mesh_s.ext_cell_ids[keep_ext].astype(np.int32) + s_off
                )
                solid_ext_area_parts.append(mesh_s.ext_area_m2[keep_ext])
                solid_ext_orient_parts.append(mesh_s.ext_orient[keep_ext])
                solid_ext_rhalf_parts.append(mesh_s.ext_r_half_m2k_per_w[keep_ext])
                solid_ext_eps_parts.append(mesh_s.ext_emissivity[keep_ext])
                solid_ext_hov_parts.append(mesh_s.ext_h_override[keep_ext])
                solid_ext_sidx_parts.append(np.full(n_keep, s_idx, dtype=np.int32))
                if mesh_s.ext_group_idx is not None:
                    solid_ext_gidx_parts.append(
                        mesh_s.ext_group_idx[keep_ext].astype(np.int32)
                    )
                else:
                    solid_ext_gidx_parts.append(np.full(n_keep, -1, dtype=np.int32))
            if mesh_s.group_records and mesh_s.ext_group_idx is not None:
                for g_i, rec in enumerate(mesh_s.group_records):
                    g_ext_mask = keep_ext & (mesh_s.ext_group_idx == g_i)
                    rec.exterior_area_mm2 = (
                        float(np.sum(mesh_s.ext_area_m2[g_ext_mask])) * 1.0e6
                        if np.any(g_ext_mask)
                        else 0.0
                    )

    board_sink_diag: np.ndarray | None = None
    board_sink_rhs: np.ndarray | None = None
    if board_sinks:
        board_sink_diag = np.zeros(n_total, dtype=np.float64)
        has_sink_offset = False
        sink_rhs_buf = np.zeros(n_total, dtype=np.float64)
        for sink in board_sinks:
            g_sink = float(sink.conductance_w_per_k)
            if g_sink <= 0.0 or not math.isfinite(g_sink):
                continue
            if sink.layer is not None and sink.layer not in layer_idx:
                continue
            w_sink = _region_overlap_weights(sink.region, x_arr, y_arr, dx_mm, dy_mm, a_board)
            sr, sc = np.nonzero(w_sink > 0.0)
            if len(sr) == 0:
                continue
            sw = w_sink[sr, sc]
            d_sink = (
                float(sink.sink_temp_c) - float(ambient_temp_c)
                if sink.sink_temp_c is not None
                else 0.0
            )
            if d_sink != 0.0:
                has_sink_offset = True
            if sink.layer is None:
                share = g_sink / float(n_layers)
                for l_s in range(n_layers):
                    g_add = share * sw
                    np.add.at(board_sink_diag, node_id[l_s, sr, sc], g_add)
                    if d_sink != 0.0:
                        np.add.at(sink_rhs_buf, node_id[l_s, sr, sc], g_add * d_sink)
            else:
                g_add = g_sink * sw
                np.add.at(board_sink_diag, node_id[layer_idx[sink.layer], sr, sc], g_add)
                if d_sink != 0.0:
                    np.add.at(sink_rhs_buf, node_id[layer_idx[sink.layer], sr, sc], g_add * d_sink)
        if has_sink_offset:
            board_sink_rhs = sink_rhs_buf

    base_surf_m2 = (
        a_board * cell_area_m2
        if a_board is not None
        else np.full((ny, nx), cell_area_m2, dtype=np.float64)
    )
    top_prim_area_m2 = base_surf_m2.copy()
    bot_prim_area_m2 = base_surf_m2.copy()
    sec_top_nodes: np.ndarray | None = None
    sec_top_cells: np.ndarray | None = None
    sec_top_area_m2: np.ndarray | None = None
    if 0 in sec_frac_by_layer:
        g0 = foil[0]
        sec_top_cells = g0.secondary_cells.astype(np.int64)
        sec_top_nodes = np.arange(
            fragment_start[0], fragment_start[0] + len(sec_top_cells), dtype=np.int64
        )
        sec_top_area_m2 = sec_frac_by_layer[0] * cell_area_m2
        sub_top = np.bincount(
            sec_top_cells, weights=sec_top_area_m2, minlength=ny * nx
        ).reshape((ny, nx))
        top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - sub_top)

    sec_bot_nodes: np.ndarray | None = None
    sec_bot_cells: np.ndarray | None = None
    sec_bot_area_m2: np.ndarray | None = None
    bot_li = n_layers - 1
    if bot_li in sec_frac_by_layer:
        gb_last = foil[bot_li]
        sec_bot_cells = gb_last.secondary_cells.astype(np.int64)
        sec_bot_nodes = np.arange(
            fragment_start[bot_li], fragment_start[bot_li] + len(sec_bot_cells), dtype=np.int64
        )
        sec_bot_area_m2 = sec_frac_by_layer[bot_li] * cell_area_m2
        sub_bot = np.bincount(
            sec_bot_cells, weights=sec_bot_area_m2, minlength=ny * nx
        ).reshape((ny, nx))
        bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - sub_bot)

    if solid_meshes_list:
        top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - solid_top_covered_m2)
        bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - solid_bot_covered_m2)

    chassis_diag: np.ndarray | None = None
    chassis_rhs: np.ndarray | None = None
    if chassis_contacts:
        chassis_diag = np.zeros(n_total, dtype=np.float64)
        chassis_rhs_buf = np.zeros(n_total, dtype=np.float64)
        has_chassis_offset = False
        for contact in chassis_contacts:
            if contact.layers is not None:
                unknown = [ln for ln in contact.layers if ln not in layer_idx]
                if unknown:
                    raise ValueError(
                        f"Chassis contact {contact.name!r} references unknown layers: {unknown!r}."
                    )
                if not contact.layers:
                    raise ValueError(f"Chassis contact {contact.name!r} layers cannot be empty.")
                target_layers = tuple(layer_idx[ln] for ln in contact.layers)
            elif contact.layer is not None:
                if contact.layer not in layer_idx:
                    raise ValueError(
                        f"Chassis contact {contact.name!r} references unknown layer {contact.layer!r}."
                    )
                target_layers = (layer_idx[contact.layer],)
            else:
                target_layers = tuple(range(n_layers))

            geom = _coerce_contact_region(contact.region)
            area_mm2 = _region_overlap_areas_mm2(
                geom, x_arr, y_arr, dx_mm, dy_mm, a_board
            )
            covered_m2 = area_mm2 * 1.0e-6
            if contact.r_tim_m2k_per_w is not None:
                h_contact = 1.0 / float(contact.r_tim_m2k_per_w)
                g_cell_grid = h_contact * covered_m2
            else:
                g_lumped = float(contact.conductance_w_per_k)  # type: ignore[arg-type]
                w_c = _region_overlap_weights(geom, x_arr, y_arr, dx_mm, dy_mm, a_board)
                g_cell_grid = g_lumped * w_c

            cr, cc = np.nonzero(g_cell_grid > 0.0)
            if len(cr) == 0:
                continue
            if 0 in target_layers:
                top_prim_area_m2 = np.maximum(0.0, top_prim_area_m2 - covered_m2)
            if bot_li in target_layers:
                bot_prim_area_m2 = np.maximum(0.0, bot_prim_area_m2 - covered_m2)
            g_cells_total = g_cell_grid[cr, cc] / float(len(target_layers))
            d_chassis = float(contact.sink_temp_c) - float(ambient_temp_c)
            if d_chassis != 0.0:
                has_chassis_offset = True

            for li in target_layers:
                if li in sec_frac_by_layer and li in foil:
                    g_foil = foil[li]
                    s_cells = g_foil.secondary_cells.astype(np.int64)
                    s_nodes = np.arange(
                        fragment_start[li], fragment_start[li] + len(s_cells), dtype=np.int64
                    )
                    cell_flat = cr * nx + cc
                    g_flat = np.zeros(ny * nx, dtype=np.float64)
                    g_flat[cell_flat] = g_cells_total
                    base_a = base_surf_m2.ravel()
                    s_frac = np.divide(
                        sec_frac_by_layer[li] * cell_area_m2,
                        np.maximum(base_a[s_cells], 1.0e-30),
                    )
                    s_frac = np.clip(s_frac, 0.0, 1.0)
                    g_sec = g_flat[s_cells] * s_frac
                    sec_sum = np.bincount(s_cells, weights=g_sec, minlength=ny * nx)
                    g_prim = np.maximum(0.0, g_flat - sec_sum)[cell_flat]
                    np.add.at(chassis_diag, node_id[li, cr, cc], g_prim)
                    np.add.at(chassis_diag, s_nodes, g_sec)
                    if d_chassis != 0.0:
                        np.add.at(chassis_rhs_buf, node_id[li, cr, cc], g_prim * d_chassis)
                        np.add.at(chassis_rhs_buf, s_nodes, g_sec * d_chassis)
                else:
                    np.add.at(chassis_diag, node_id[li, cr, cc], g_cells_total)
                    if d_chassis != 0.0:
                        np.add.at(
                            chassis_rhs_buf, node_id[li, cr, cc], g_cells_total * d_chassis
                        )
        if has_chassis_offset:
            chassis_rhs = chassis_rhs_buf
    return {
        "solid_ext_nodes_parts": solid_ext_nodes_parts,
        "solid_ext_area_parts": solid_ext_area_parts,
        "solid_ext_orient_parts": solid_ext_orient_parts,
        "solid_ext_rhalf_parts": solid_ext_rhalf_parts,
        "solid_ext_eps_parts": solid_ext_eps_parts,
        "solid_ext_hov_parts": solid_ext_hov_parts,
        "solid_ext_sidx_parts": solid_ext_sidx_parts,
        "solid_ext_gidx_parts": solid_ext_gidx_parts,
        "solid_fix_nodes_parts": solid_fix_nodes_parts,
        "solid_fix_g_parts": solid_fix_g_parts,
        "solid_fix_t_parts": solid_fix_t_parts,
        "solid_fix_sidx_parts": solid_fix_sidx_parts,
        "solid_patch_rhs_w": solid_patch_rhs_w,
        "solid_heat_cap_j_per_k": solid_heat_cap_j_per_k,
        "junction_solid_branches": junction_solid_branches,
        "solid_group_contacts": solid_group_contacts,
        "top_prim_area_m2": top_prim_area_m2,
        "bot_prim_area_m2": bot_prim_area_m2,
        "sec_top_nodes": sec_top_nodes,
        "sec_top_cells": sec_top_cells,
        "sec_top_area_m2": sec_top_area_m2,
        "sec_bot_nodes": sec_bot_nodes,
        "sec_bot_cells": sec_bot_cells,
        "sec_bot_area_m2": sec_bot_area_m2,
        "board_sink_diag": board_sink_diag,
        "board_sink_rhs": board_sink_rhs,
        "chassis_diag": chassis_diag,
        "chassis_rhs": chassis_rhs,
    }
