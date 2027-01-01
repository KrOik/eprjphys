"""Board-level coupled electro-thermal 2.5D solver and secondary rail terminal resolution."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

import numpy as np

from eprjphys.core.dc_precheck import dc_reference
from eprjphys.core.intent import PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.progressive import current_progressive_tracker, emit_solver_event
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.dc_ir_25d import (
    CachedDCIRModel,
    DcIr25DResult,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_from_board,
    solve_roi_refined_ir,
)
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig, RoiBcMode
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.mesh_geometry import board_layer_z_positions_mm
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.thermal_board_extract import (
    _CONN_REF_RE,
    _USB_REF_RE,
    compute_board_outline_and_edge,
    extract_board_end_heat_sinks,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
    extract_stackup_layer_thermal_k,
    resolve_copper_fill_rasterizer,
)
from eprjphys.solvers.thermal_contact_overlap import _contact_region_cache_key
from eprjphys.solvers.thermal_convection import _coerce_thermal_via
from eprjphys.solvers.thermal_coupled import _report_iteration, solve_thermal_25d
from eprjphys.solvers.thermal_model import CachedThermalModel
from eprjphys.solvers.thermal_specs import (
    BoardHeatSinkSpec,
    CoupledElectroThermal25DResult,
    ElectroThermalIteration,
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    build_thermal_material_props,
    default_thermal_material_props,
    parse_chassis_contact_specs,
    parse_edge_clamp_specs,
)
from eprjphys.solvers.via_check import check_via_currents


def _resolve_secondary_rail_terminals(
    board: BoardGeometry,
    sec_net: str,
    primary_source_refs: Sequence[str],
    primary_sink_refs: Sequence[str],
    intent: PowerIntent | None,
) -> tuple[list[str], list[str], float, Mapping[str, float] | None]:
    """Resolve (source_refs, sink_refs, v_source, sink_weights) for a secondary coupled net."""
    if intent is not None:
        r_sec = intent.get_rail(sec_net)
        if r_sec is not None and r_sec.source_refs and r_sec.load_refs:
            weights: Mapping[str, float] | None = r_sec.sink_weights or None
            if weights is None and r_sec.sink_currents:
                s_tot = sum(max(float(v), 0.0) for v in r_sec.sink_currents.values())
                if s_tot > 0.0:
                    weights = {
                        k: max(float(v), 0.0) / s_tot for k, v in r_sec.sink_currents.items()
                    }
            v_nom = float(r_sec.nominal_voltage_v) if r_sec.nominal_voltage_v else 3.3
            return list(r_sec.source_refs), list(r_sec.load_refs), v_nom, weights

    net_refs_ordered: list[str] = []
    seen_refs: set[str] = set()
    for pad in board.pads:
        if pad.is_conductive and pad.refdes and pad.net == sec_net and pad.refdes not in seen_refs:
            seen_refs.add(pad.refdes)
            net_refs_ordered.append(pad.refdes)

    net_info = board.nets.get(sec_net)
    is_gnd = (net_info is not None and net_info.is_ground) or is_ground_net_name(sec_net)
    if is_gnd and primary_source_refs and primary_sink_refs:
        g_src = [r for r in primary_source_refs if r in seen_refs]
        g_snk = [r for r in primary_sink_refs if r in seen_refs and r not in g_src]
        if g_src and g_snk:
            return g_src, g_snk, 0.0, None

    try:
        from eprjphys.core.intent import draft_power_intent_from_board

        draft = draft_power_intent_from_board(board)
        r_draft = draft.get_rail(sec_net)
        if r_draft is not None and r_draft.source_refs and r_draft.load_refs:
            v_nom = float(r_draft.nominal_voltage_v) if r_draft.nominal_voltage_v else 3.3
            return list(r_draft.source_refs), list(r_draft.load_refs), v_nom, None
    except Exception:
        pass

    if len(net_refs_ordered) >= 2:
        src_cands = [
            r for r in net_refs_ordered if _CONN_REF_RE.match(r) or _USB_REF_RE.match(r)
        ]
        if src_cands and len(src_cands) < len(net_refs_ordered):
            snk_cands = [r for r in net_refs_ordered if r not in set(src_cands)]
            return src_cands, snk_cands, (0.0 if is_gnd else 3.3), None
        return [net_refs_ordered[0]], net_refs_ordered[1:], (0.0 if is_gnd else 3.3), None

    raise ValueError(
        f"Cannot resolve distinct source and sink component pads for extra rail {sec_net!r}."
    )


def solve_coupled_electro_thermal_from_board(
    board: BoardGeometry,
    net: str,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    *,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    heat_sources: Sequence[HeatSourceSpec] = (),
    extra_thermal_vias: Sequence[ThermalViaSpec] = (),
    extra_rail_currents_a: Mapping[str, float] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    include_board_outline: bool = True,
    edge_cooling: bool | None = None,
    include_tht_vias: bool = True,
    include_connector_sinks: bool = True,
    connector_cooling: bool | None = None,
    connector_conductance_w_per_k: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    ambient_temp_c: float = 25.0,
    materials: ThermalMaterialProps | None = None,
    default_board_thickness_mm: float = 1.6,
    damping: float = 0.7,
    tol_c: float = 1.0e-2,
    max_iter: int = 30,
    max_safe_temp_c: float = 250.0,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
    use_cache: bool = True,
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
    discretization: BoardDiscretization | None = None,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    roi_bc_mode: RoiBcMode = "flux_matched",
    max_rois: int = 3,
    on_cold_dc: Callable[[DcIr25DResult], None] | None = None,
) -> CoupledElectroThermal25DResult:
    """Run bidirectionally coupled 2.5D electro-thermal solve directly on a BoardGeometry.

    Integrates component package heat dissipation from `intent.devices` and/or `device_powers`,
    supports per-component/pin `sink_currents` / `sink_weights`, and caches rasterized copper
    masks, via stencils, and FVM topology across fixed-point iterations (`use_cache=True`).
    Both on_cold_dc and the scoped cold_dc event borrow the same read-only-by-contract
    first DC solution, before board fill or thermal matrix assembly.
    """
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if tol_c <= 0.0:
        raise ValueError("tol_c must be positive.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")
    check_solver_cancelled()

    if refine_hotspots and roi_bc_mode != "schur" and not coupled_roi and contact_calibration:
        raise ValueError("Calibrated ROI requires roi_bc_mode='schur'.")
    # Pull rail defaults from intent if provided and caller left kwargs unset.
    eff_source_refs = list(source_refs)
    eff_sink_refs = list(sink_refs)
    eff_total_current = total_current_a
    eff_sink_currents = sink_currents
    eff_sink_weights = sink_weights
    if intent is not None:
        rail = intent.get_rail(net)
        if rail is not None:
            if not eff_source_refs and sources is None:
                eff_source_refs = list(rail.source_refs)
            if not eff_sink_refs and sinks is None:
                eff_sink_refs = list(rail.load_refs)
            if eff_total_current is None and rail.max_current_a is not None:
                eff_total_current = float(rail.max_current_a)
            if eff_sink_currents is None and rail.sink_currents:
                eff_sink_currents = rail.sink_currents
            if eff_sink_weights is None and rail.sink_weights:
                eff_sink_weights = rail.sink_weights

    # Merge explicit heat_sources with board-mapped device heat sources (explicit wins by name).
    explicit_names = {hs.name for hs in heat_sources}
    auto_heat_sources = [
        hs
        for hs in extract_device_heat_sources_from_board(
            board,
            intent=intent,
            device_powers=device_powers,
        )
        if hs.name not in explicit_names
    ]
    all_heat_sources: list[HeatSourceSpec] = list(heat_sources) + auto_heat_sources

    # Thermal spreading and convection occur across the entire PCB, not just the
    # bounding box of the solved power net. Default to the full board bounding box
    # whenever the caller did not specify explicit bounds or a shared discretization.
    eff_bounds_mm = bounds_mm
    eff_dx_mm = dx_mm
    eff_dy_mm = dy_mm
    if eff_bounds_mm is None and discretization is None:
        board_bbox = board.bounding_box_mm()
        if board_bbox is not None:
            bx0, by0, bx1, by1 = board_bbox
            if board.outline and board.outline.exterior_mm:
                eff_bounds_mm = (bx0, by0, bx1, by1)
            else:
                pad_mm = max(float(dx_mm), float(dy_mm))
                eff_bounds_mm = (bx0 - pad_mm, by0 - pad_mm, bx1 + pad_mm, by1 + pad_mm)
            n_cu_layers = len(board.copper_layers())
            if n_cu_layers >= 6 and eff_dx_mm > 0.0 and eff_dy_mm > 0.0:
                cap_cells = min(max_grid_cells, 500_000)
                if cap_cells >= n_cu_layers * 9:
                    span_x = max(0.0, eff_bounds_mm[2] - eff_bounds_mm[0])
                    span_y = max(0.0, eff_bounds_mm[3] - eff_bounds_mm[1])
                    while True:
                        est_nx = math.ceil(span_x / eff_dx_mm + 2 - 1e-9)
                        est_ny = math.ceil(span_y / eff_dy_mm + 2 - 1e-9)
                        est_cells = n_cu_layers * est_nx * est_ny
                        if est_cells <= cap_cells:
                            break
                        scale = 1.02 * math.sqrt(est_cells / cap_cells)
                        eff_dx_mm *= scale
                        eff_dy_mm *= scale

    ir_model: CachedDCIRModel | None = None
    uncached_deep_stack = discretization is None and len(board.copper_layers()) >= 6
    if use_cache:
        ir_model = CachedDCIRModel.from_board(
            board=board,
            net=net,
            sources=sources,
            discretization=discretization,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_mm=eff_dx_mm,
            dy_mm=eff_dy_mm,
            bounds_mm=eff_bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            use_cut_cells=not uncached_deep_stack,
        )
        if roi_bc_mode == "schur" and coupled_roi is None:
            coupled_roi = CoupledRoiConfig.from_spacing(
                ir_model.dx_mm, ir_model.dy_mm, roi_dx_mm, max_rois=max_rois,
            )
        ir_cold = ir_model.solve_with_temperature(
            temp_c=ambient_temp_c, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
        )
    else:
        ir_cold = solve_dc_ir_from_board(
            board=board,
            net=net,
            sources=sources,
            discretization=discretization,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_mm=eff_dx_mm,
            dy_mm=eff_dy_mm,
            bounds_mm=eff_bounds_mm,
            temp_c=ambient_temp_c,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            roi_bc_mode=roi_bc_mode, roi_dx_mm=roi_dx_mm, max_rois=max_rois,
            coupled_roi=coupled_roi, contact_calibration=contact_calibration,
        )
        if roi_bc_mode == "schur" and coupled_roi is None:
            coupled_roi = CoupledRoiConfig.from_spacing(
                ir_cold.dx_mm, ir_cold.dy_mm, roi_dx_mm, max_rois=max_rois,
            )

    check_solver_cancelled()
    if on_cold_dc is not None:
        on_cold_dc(ir_cold)
    if current_progressive_tracker() is not None or on_cold_dc is not None:
        emit_solver_event("cold_dc", ir_cold)
        record_progress_hook("cold_dc", ir_cold.active_cell_count)
    check_solver_cancelled()

    grid_bounds = (
        float(ir_cold.x_coords_mm[0] - 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[0] - 0.5 * ir_cold.dy_mm),
        float(ir_cold.x_coords_mm[-1] + 0.5 * ir_cold.dx_mm),
        float(ir_cold.y_coords_mm[-1] + 0.5 * ir_cold.dy_mm),
    )

    can_share_thermal = bool(
        use_cache
        and discretization is not None
        and hasattr(discretization, "get_or_build_thermal_model")
    )

    if discretization is not None:
        # Validate the actual lattice for both native cut cells and regular
        # grids. The thermal foil is board-wide, independent of the DC rail.
        board_fill = discretization.board_copper_fill({net: ir_cold})
    else:
        board_fill = resolve_copper_fill_rasterizer()(
            board,
            ir_cold.layer_names,
            ir_cold.x_coords_mm,
            ir_cold.y_coords_mm,
            ir_cold.dx_mm,
            ir_cold.dy_mm,
            {net: ir_cold},
        )

    base_vias: Sequence[ThermalViaSpec | ViaSpec | Via] = (
        extract_board_thermal_vias(board) if include_tht_vias else board.vias
    )
    all_thermal_vias: list[ThermalViaSpec | ViaSpec | Via] = list(base_vias) + list(
        extra_thermal_vias
    )
    z_map = board_layer_z_positions_mm(
        board, default_board_thickness_mm=default_board_thickness_mm
    )
    device_power_w = float(sum(max(hs.power_w, 0.0) for hs in all_heat_sources))

    th_env = getattr(intent, "thermal_env", None) if intent is not None else None
    eff_edge_cooling = (
        bool(edge_cooling)
        if edge_cooling is not None
        else (
            bool(getattr(th_env, "edge_cooling", True))
            if (th_env is not None and getattr(th_env, "edge_cooling", None) is not None)
            else True
        )
    )
    eff_conn_cooling = (
        bool(connector_cooling)
        if connector_cooling is not None
        else (
            bool(getattr(th_env, "connector_cooling", include_connector_sinks))
            if (
                th_env is not None
                and getattr(th_env, "connector_cooling", None) is not None
                and include_connector_sinks
            )
            else bool(include_connector_sinks)
        )
    )
    eff_conn_cond = (
        connector_conductance_w_per_k
        if connector_conductance_w_per_k is not None
        else (getattr(th_env, "connector_conductance_w_per_k", None) if th_env is not None else None)
    )

    board_area_frac: np.ndarray | None = None
    raw_edge_perim_m: np.ndarray | None = None
    edge_perim_m: np.ndarray | None = None
    if include_board_outline:
        board_area_frac, raw_edge_perim_m = compute_board_outline_and_edge(
            board,
            ir_cold.x_coords_mm,
            ir_cold.y_coords_mm,
            ir_cold.dx_mm,
            ir_cold.dy_mm,
        )
        if eff_edge_cooling:
            edge_perim_m = raw_edge_perim_m

    board_sinks: list[BoardHeatSinkSpec] = []
    if eff_conn_cooling:
        board_sinks = extract_board_end_heat_sinks(board)
        if eff_conn_cond:
            totals_by_ref: dict[str, float] = {}
            for sk in board_sinks:
                r_key = sk.name.split(".", 1)[0]
                totals_by_ref[r_key] = totals_by_ref.get(r_key, 0.0) + sk.conductance_w_per_k
            unknown_refs = set(eff_conn_cond) - set(totals_by_ref)
            if unknown_refs:
                raise ValueError(
                    f"Unknown connector heat sink refdes: {sorted(unknown_refs)!r}."
                )
            scaled_sinks: list[BoardHeatSinkSpec] = []
            for sk in board_sinks:
                r_key = sk.name.split(".", 1)[0]
                if r_key in eff_conn_cond:
                    g_target = float(eff_conn_cond[r_key])
                    if not math.isfinite(g_target) or g_target < 0.0:
                        raise ValueError(
                            f"connector_conductance_w_per_k[{r_key!r}] must be non-negative finite."
                        )
                    tot_r = totals_by_ref[r_key]
                    if g_target > 0.0 and tot_r > 0.0:
                        scaled_sinks.append(
                            replace(
                                sk,
                                conductance_w_per_k=sk.conductance_w_per_k * g_target / tot_r,
                            )
                        )
                else:
                    scaled_sinks.append(sk)
            board_sinks = scaled_sinks

    if materials is not None:
        eff_mats = materials = materials.with_coatings(board)
    elif th_env is not None:
        b_area_m2 = (
            float(board_area_frac.sum()) * mm_to_m(ir_cold.dx_mm) * mm_to_m(ir_cold.dy_mm)
            if board_area_frac is not None
            else None
        )
        b_perim_m = (
            float(raw_edge_perim_m.sum())
            if (raw_edge_perim_m is not None and float(raw_edge_perim_m.sum()) > 0.0)
            else None
        )
        eff_mats = materials = build_thermal_material_props(
            board=board,
            ambient_temp_c=ambient_temp_c,
            convection=getattr(th_env, "convection", "horizontal") or "horizontal",
            airflow_m_per_s=getattr(th_env, "airflow_m_per_s", None),
            airflow_side=getattr(th_env, "airflow_side", "both") or "both",
            airflow_char_length_mm=getattr(th_env, "airflow_char_length_mm", None),
            h_conv_top_w_per_m2k=getattr(th_env, "h_conv_top_w_per_m2k", None),
            h_conv_bottom_w_per_m2k=getattr(th_env, "h_conv_bottom_w_per_m2k", None),
            radiation=bool(getattr(th_env, "radiation", True)),
            emissivity=float(getattr(th_env, "emissivity", 0.85)),
            radiation_sink_temp_c=getattr(th_env, "radiation_sink_temp_c", None),
            edge_clamps=parse_edge_clamp_specs(getattr(th_env, "edge_clamps", None)),
            small_board_convection=bool(getattr(th_env, "small_board_convection", True)),
            edge_cooling=eff_edge_cooling,
            board_area_m2=b_area_m2,
            board_perimeter_m=b_perim_m,
        )
    else:
        eff_mats = materials = default_thermal_material_props().with_coatings(board)
    chassis_contacts = (
        parse_chassis_contact_specs(getattr(th_env, "chassis_contacts", None))
        if th_env is not None
        else ()
    )

    if (
        include_board_outline
        and not eff_edge_cooling
        and eff_mats.convection_char_length_m is None
        and eff_mats.convection_orientation != "vertical"
        and board_area_frac is not None
        and raw_edge_perim_m is not None
        and float(raw_edge_perim_m.sum()) > 1.0e-6
    ):
        eff_mats = materials = replace(
            eff_mats,
            convection_char_length_m=max(
                float(board_area_frac.sum())
                * mm_to_m(ir_cold.dx_mm)
                * mm_to_m(ir_cold.dy_mm)
                / float(raw_edge_perim_m.sum()),
                1.0e-4,
            ),
        )

    layer_k_map = extract_stackup_layer_thermal_k(board, ir_cold.layer_names, eff_mats)

    extra_ir_models: dict[str, CachedDCIRModel] = {}
    return_net = None
    if include_loop_gnd:
        from eprjphys.solvers.loop_ir import build_return_model

        path, ground = build_return_model(
            board, net, ir_cold, gnd_net=gnd_net, intent=intent,
            sources=sources, sinks=sinks, source_refs=eff_source_refs, sink_refs=eff_sink_refs,
            v_source=v_source, total_current_a=eff_total_current,
            sink_currents=eff_sink_currents, sink_weights=eff_sink_weights,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells, solver=solver,
        )
        return_net = path.net
        extra_ir_models[return_net] = ground
    extra_rail_specs: dict[str, tuple[list[str], list[str], float, Mapping[str, float] | None, float]] = {}
    if extra_rail_currents_a:
        for sec_net_raw, sec_amps_raw in extra_rail_currents_a.items():
            sec_net = str(sec_net_raw)
            if sec_net == net:
                raise ValueError(
                    f"Primary net {net!r} cannot also be passed in extra_rail_currents_a."
                )
            sec_amps = float(sec_amps_raw)
            if not math.isfinite(sec_amps) or sec_amps < 0.0:
                raise ValueError(
                    f"extra_rail_currents_a[{sec_net!r}] must be non-negative finite."
                )
            if sec_amps == 0.0:
                continue
            if sec_net == return_net:
                raise ValueError("The coupled return net must not be counted as an extra rail.")
            s_srcs, s_snks, s_v, s_w = _resolve_secondary_rail_terminals(
                board, sec_net, eff_source_refs, eff_sink_refs, intent
            )
            if use_cache:
                sec_model = CachedDCIRModel.from_board(
                    board=board,
                    net=sec_net,
                    discretization=discretization,
                    source_refs=s_srcs,
                    sink_refs=s_snks,
                    v_source=s_v,
                    total_current_a=sec_amps,
                    sink_weights=s_w,
                    dx_mm=ir_cold.dx_mm,
                    dy_mm=ir_cold.dy_mm,
                    bounds_mm=grid_bounds if discretization is None else None,
                    default_board_thickness_mm=default_board_thickness_mm,
                    top_n_hotspots=top_n_hotspots,
                    max_grid_cells=max_grid_cells,
                    auto_coarsen=False,
                    solver=solver,
                    ignore_disconnected_sinks=True,
                    use_cut_cells=not uncached_deep_stack,
                )
                extra_ir_models[sec_net] = sec_model
            else:
                extra_rail_specs[sec_net] = (s_srcs, s_snks, s_v, s_w, sec_amps)

    def _build_th_model() -> CachedThermalModel:
        th_layers_local = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=board_fill[i],
                z_mm=z_map.get(name, z_val),
                k_cu_w_per_mk=layer_k_map.get(name, (None, None, None))[0],
                k_diel_xy_w_per_mk=layer_k_map.get(name, (None, None, None))[1],
                k_diel_z_w_per_mk=layer_k_map.get(name, (None, None, None))[2],
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_cold.layer_names,
                    ir_cold.layer_thicknesses_m,
                    ir_cold.layer_z_mm,
                    strict=True,
                )
            )
        ]
        return CachedThermalModel.from_specs(
            layers=th_layers_local,
            x_coords_mm=ir_cold.x_coords_mm,
            y_coords_mm=ir_cold.y_coords_mm,
            dx_mm=ir_cold.dx_mm,
            dy_mm=ir_cold.dy_mm,
            heat_sources=all_heat_sources,
            thermal_vias=all_thermal_vias,
            ambient_temp_c=ambient_temp_c,
            materials=materials,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            solver=solver,
            board_area_fraction=board_area_frac,
            edge_perimeter_m=edge_perim_m,
            board_sinks=board_sinks,
            chassis_contacts=chassis_contacts,
        )

    th_solve_lock: threading.Lock | None = None
    th_layers: list[ThermalLayerSpec] = []
    if not use_cache:
        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=thick,
                copper_fill=board_fill[i],
                z_mm=z_map.get(name, z_val),
                k_cu_w_per_mk=layer_k_map.get(name, (None, None, None))[0],
                k_diel_xy_w_per_mk=layer_k_map.get(name, (None, None, None))[1],
                k_diel_z_w_per_mk=layer_k_map.get(name, (None, None, None))[2],
            )
            for i, (name, thick, z_val) in enumerate(
                zip(
                    ir_cold.layer_names,
                    ir_cold.layer_thicknesses_m,
                    ir_cold.layer_z_mm,
                    strict=True,
                )
            )
        ]
        th_model: CachedThermalModel | None = None
    elif can_share_thermal and discretization is not None:
        mats_key = replace(
            eff_mats,
            edge_clamps=tuple(
                (
                    tuple(c.start_mm),
                    tuple(c.end_mm),
                    float(c.strip_width_mm),
                    float(c.temperature_c),
                    tuple(c.layers) if c.layers is not None else None,
                )
                for c in eff_mats.edge_clamps
            ),
        )
        chassis_contacts_key = tuple(
            (
                str(c.name),
                _contact_region_cache_key(c.region),
                float(c.sink_temp_c),
                c.layer,
                tuple(c.layers) if c.layers is not None else None,
                float(c.r_tim_m2k_per_w) if c.r_tim_m2k_per_w is not None else None,
                float(c.conductance_w_per_k) if c.conductance_w_per_k is not None else None,
            )
            for c in chassis_contacts
        )
        # The cache belongs to the immutable board snapshot. Only share a
        # factorization on exactly matching axes, sources and Robin contacts.
        # Mutable masks/lists are valid inputs but have no stable cache key.
        th_cache_key = (
            ir_cold.layer_names,
            tuple(ir_cold.layer_thicknesses_m),
            tuple(ir_cold.layer_z_mm),
            float(ir_cold.dx_mm),
            float(ir_cold.dy_mm),
            ir_cold.x_coords_mm.tobytes(),
            ir_cold.y_coords_mm.tobytes(),
            float(ambient_temp_c),
            float(default_board_thickness_mm),
            bool(include_board_outline),
            bool(eff_edge_cooling),
            bool(include_tht_vias),
            tuple(board_sinks),
            chassis_contacts_key,
            mats_key,
            tuple(all_heat_sources),
            tuple(_coerce_thermal_via(v) for v in extra_thermal_vias),
            str(solver),
            max_grid_cells,
        )
        try:
            hash(th_cache_key)
        except TypeError:
            th_model = _build_th_model()
        else:
            th_model, th_solve_lock = discretization.get_or_build_thermal_model(
                th_cache_key, _build_th_model
            )
    else:
        th_model = _build_th_model()

    def _maybe_attach_roi(ir_final: DcIr25DResult, t_final: np.ndarray) -> None:
        if not refine_hotspots or coupled_roi is not None:
            return
        ir_final.roi_refinement = solve_roi_refined_ir(
            board=board,
            net=net,
            coarse_result=ir_final,
            sources=sources,
            sinks=sinks,
            source_refs=eff_source_refs,
            sink_refs=eff_sink_refs,
            v_source=v_source,
            total_current_a=eff_total_current,
            sink_currents=eff_sink_currents,
            sink_weights=eff_sink_weights,
            dx_coarse_mm=ir_final.dx_mm,
            dy_coarse_mm=ir_final.dy_mm,
            dx_fine_mm=roi_dx_mm,
            bc_mode=roi_bc_mode,
            max_rois=max_rois,
            temp_c=t_final,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )

    cold_dc = dc_reference(ir_cold)
    temp_field = np.full_like(ir_cold.voltage_v, float(ambient_temp_c), dtype=np.float64)
    trace: list[ElectroThermalIteration] = []
    raw_diffs: list[float] = []
    peak_temps: list[float] = []
    last_ir = ir_cold
    last_extra_ir: dict[str, DcIr25DResult] = {}
    last_joule_map_w: np.ndarray = ir_cold.joule_power_map_w
    last_joule_w: float = ir_cold.joule_power_w
    last_th: Thermal25DResult | None = None
    last_h_min: float | None = None

    def fresh_rail(which, kwargs):
        return CachedDCIRModel.from_board(
            board, which, discretization=discretization, dx_mm=ir_cold.dx_mm, dy_mm=ir_cold.dy_mm,
            bounds_mm=grid_bounds if discretization is None else None,
            default_board_thickness_mm=default_board_thickness_mm,
            max_grid_cells=max_grid_cells, solver=solver, **kwargs)

    # Only a physical split board needs geometry-aware transfer without caching.
    uncached_split = False
    if not use_cache:
        temp_model = _build_th_model()
        uncached_split = bool(len(temp_model.sec_all_nodes))
        if uncached_split:
            th_model = temp_model
        del temp_model

    def bindings():
        return {key: th_model.bind_rail_fragments(m)
                for key, m in [(net, ir_model), *extra_ir_models.items()]
                if th_model is not None and m is not None and len(th_model.sec_all_nodes)}

    fragments = bindings()
    fragment_c = next_fragment_c = None

    for step in range(1, max_iter + 1):
        check_solver_cancelled()
        if uncached_split:
            if step > 1:
                th_model = _build_th_model()
            ir_model = fresh_rail(net, dict(
                sources=sources, sinks=sinks, source_refs=eff_source_refs, sink_refs=eff_sink_refs,
                total_current_a=eff_total_current, sink_currents=eff_sink_currents,
                sink_weights=eff_sink_weights, v_source=v_source,
                ignore_disconnected_sinks=ignore_disconnected_sinks))
            for key, (srcs, snks, volts, weights, amps) in extra_rail_specs.items():
                extra_ir_models[key] = fresh_rail(key, dict(
                    source_refs=srcs, sink_refs=snks, v_source=volts, total_current_a=amps,
                    sink_weights=weights, ignore_disconnected_sinks=True))
            fragments = bindings()
        active_models = {key: f.at_temperature(fragment_c) for key, f in fragments.items()}
        if step == 1:
            ir_res = ir_cold
        elif ir_model is not None:
            ir_res = active_models.get(net, ir_model).solve_with_temperature(
                temp_c=temp_field, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )
        else:
            ir_res = solve_dc_ir_from_board(
                discretization=discretization,
                board=board,
                net=net,
                sources=sources,
                sinks=sinks,
                source_refs=eff_source_refs,
                sink_refs=eff_sink_refs,
                v_source=v_source,
                total_current_a=eff_total_current,
                sink_currents=eff_sink_currents,
                sink_weights=eff_sink_weights,
                dx_mm=ir_cold.dx_mm,
                dy_mm=ir_cold.dy_mm,
                bounds_mm=grid_bounds if discretization is None else None,
                temp_c=temp_field,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                auto_coarsen=False,
                solver=solver,
                ignore_disconnected_sinks=ignore_disconnected_sinks,
                coupled_roi=coupled_roi, contact_calibration=contact_calibration,
            )

        extra_ir_step: dict[str, DcIr25DResult] = {}
        if extra_ir_models or extra_rail_specs:
            combined_joule_map_w = ir_res.joule_power_map_w.copy()
            combined_joule_w = float(ir_res.joule_power_w)
            for s_net, s_mod in extra_ir_models.items():
                is_return = s_net == return_net
                s_res = active_models.get(s_net, s_mod).solve_with_temperature(
                    temp_c=temp_field,
                    coupled_roi=coupled_roi if is_return else None,
                    contact_calibration=contact_calibration if is_return else None,
                )
                extra_ir_step[s_net] = s_res
                combined_joule_map_w += s_res.joule_power_map_w
                combined_joule_w += float(s_res.joule_power_w)
            for s_net, (s_srcs, s_snks, s_v, s_w, s_amps) in extra_rail_specs.items():
                if s_net in extra_ir_models:
                    continue
                s_res = solve_dc_ir_from_board(
                    discretization=discretization,
                    board=board,
                    net=s_net,
                    source_refs=s_srcs,
                    sink_refs=s_snks,
                    v_source=s_v,
                    total_current_a=s_amps,
                    sink_weights=s_w,
                    dx_mm=ir_cold.dx_mm,
                    dy_mm=ir_cold.dy_mm,
                    bounds_mm=grid_bounds if discretization is None else None,
                    temp_c=temp_field,
                    default_board_thickness_mm=default_board_thickness_mm,
                    top_n_hotspots=top_n_hotspots,
                    max_grid_cells=max_grid_cells,
                    auto_coarsen=False,
                    solver=solver,
                    ignore_disconnected_sinks=True,
                )
                extra_ir_step[s_net] = s_res
                combined_joule_map_w += s_res.joule_power_map_w
                combined_joule_w += float(s_res.joule_power_w)
        else:
            combined_joule_map_w = ir_res.joule_power_map_w
            combined_joule_w = float(ir_res.joule_power_w)

        fragment_w = None
        for key, f in fragments.items():
            watts = f.losses(active_models[key], ir_res if key == net else extra_ir_step[key], temp_field)
            if watts is not None:
                fragment_w = watts if fragment_w is None else fragment_w + watts

        def _run_th_solve(
            _th_model=th_model,
            _combined_joule_map_w=combined_joule_map_w,
            _temp_field=temp_field,
            _fragment_w=fragment_w,
        ) -> Thermal25DResult:
            nonlocal last_h_min, next_fragment_c
            assert _th_model is not None
            solved = _th_model.solve_with_joule(
                joule_power_map_w=_combined_joule_map_w,
                initial_temp_c=_temp_field,
                _fragment_w=_fragment_w,
                rad_max_iter=8,
                top_n_hotspots=top_n_hotspots,
            )
            # Read under the same lock. Another rail may use this model
            # before the next iteration of the current electro-thermal solve.
            last_h_min = _th_model._last_min_h_eff_w_per_m2k
            next_fragment_c = ambient_temp_c + _th_model._last_delta_t_flat[_th_model.sec_all_nodes]
            return solved

        skip_th_solve = False
        if th_model is not None:
            # Exact M-matrix monotone upper bound on large grids: when temperature-induced Joule
            # power perturbation |dP_i| <= eta * P_prev_i everywhere (and no fixed edge clamps),
            # ||T_new - T_prev||_inf <= eta * peak_temp_rise_c_prev is guaranteed mathematically.
            if (
                step >= 2
                and last_th is not None
                and last_th.boundary_converged
                and not include_loop_gnd
                and not len(th_model.sec_all_nodes)
                and th_model.n_grid >= 50_000
                and not eff_mats.edge_clamps
                and not any(float(c.sink_temp_c) != float(ambient_temp_c) for c in chassis_contacts)
                and (
                    eff_mats.radiation_sink_temp_c is None
                    or float(eff_mats.radiation_sink_temp_c) == float(ambient_temp_c)
                )
                # The raster power bound assumes source and Joule watts share a node.
                and all(np.array_equal(s.cell_ids, s.contact_nodes) for s in th_model.surface_specs)
                and last_th.peak_temp_rise_c >= 0.0
            ):
                prev_tot_p = th_model.device_power_map_w + last_joule_map_w
                dp_abs = np.abs(combined_joule_map_w - last_joule_map_w)
                max_prev_p = float(np.max(prev_tot_p, initial=0.0))
                major = (prev_tot_p > max(1e-30, 1e-9 * max_prev_p)) & (dp_abs > 0.0)
                minor_q = float(np.sum(dp_abs[~major]))
                eta = (
                    float(np.max(dp_abs[major] / prev_tot_p[major]))
                    if np.any(major)
                    else 0.0
                )
                # Use the actual minimum solved effective surface film coefficient (never static defaults).
                active_h_min = last_h_min
                if active_h_min is None:
                    active_h_min = min(
                        max(last_th.mean_h_conv_top_w_per_m2k, 0.1),
                        max(last_th.mean_h_conv_bottom_w_per_m2k, 0.1),
                    )
                h_min = max(float(active_h_min), 0.1)
                if th_model.board_area_fraction is not None:
                    minor_mask = ~major & (dp_abs > 0.0)
                    frac_3d = np.broadcast_to(th_model.board_area_fraction[None, :, :], dp_abs.shape)
                    nz_fracs = frac_3d[minor_mask & (frac_3d > 0.0)]
                    min_area_frac = max(float(np.min(nz_fracs)), 1.0e-3) if nz_fracs.size else 1.0
                else:
                    min_area_frac = 1.0
                eff_cell_area_m2 = th_model.cell_area_m2 * min_area_frac
                r_1d_max = (
                    mm_to_m(max(default_board_thickness_mm, 0.1))
                    / (max(eff_mats.k_fr4_z_w_per_mk, 0.05) * eff_cell_area_m2)
                    + 1.0 / (h_min * eff_cell_area_m2)
                )
                if eta * last_th.peak_temp_rise_c + minor_q * r_1d_max <= 0.25 * tol_c:
                    # Refresh power_map_w, total_power_w, and heat_balance_error_w so th_res is never stale.
                    new_pmap = last_th.power_map_w + (combined_joule_map_w - last_joule_map_w)
                    new_tot_p = last_th.total_power_w + (combined_joule_w - last_joule_w)
                    new_err = abs(
                        last_th.ambient_heat_w + sum(last_th.clamp_heat_w) - new_tot_p
                    )
                    if new_err <= max(1.0e-6, 1.0e-4 * max(new_tot_p, 1.0)):
                        th_res = replace(
                            last_th,
                            power_map_w=new_pmap,
                            total_power_w=new_tot_p,
                            heat_balance_error_w=new_err,
                        )
                        skip_th_solve = True
            if not skip_th_solve:
                if th_solve_lock is None:
                    th_res = _run_th_solve()
                else:
                    with th_solve_lock:
                        th_res = _run_th_solve()
        else:
            th_res = solve_thermal_25d(
                layers=th_layers,
                x_coords_mm=ir_res.x_coords_mm,
                y_coords_mm=ir_res.y_coords_mm,
                dx_mm=ir_res.dx_mm,
                dy_mm=ir_res.dy_mm,
                joule_power_map_w=combined_joule_map_w,
                heat_sources=all_heat_sources,
                thermal_vias=all_thermal_vias,
                ambient_temp_c=ambient_temp_c,
                materials=materials,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                solver=solver,
                initial_temp_c=temp_field,
                board_area_fraction=board_area_frac,
                edge_perimeter_m=edge_perim_m,
                board_sinks=board_sinks,
            )

        last_ir = ir_res
        last_extra_ir = extra_ir_step
        if return_net is not None:
            th_res.ground_joule_power_w = extra_ir_step[return_net].joule_power_w
            th_res.return_net = return_net
            th_res.return_notes = tuple(path.notes)
        last_joule_map_w = combined_joule_map_w
        last_joule_w = combined_joule_w
        last_th = th_res
        raw_diff = float(np.max(np.abs(th_res.temperature_c - temp_field)))
        if next_fragment_c is not None and len(next_fragment_c):
            old = ambient_temp_c if fragment_c is None else fragment_c
            raw_diff = max(raw_diff, float(np.max(abs(next_fragment_c-old))))
            fragment_c = next_fragment_c if step == 1 else damping*next_fragment_c + (1-damping)*old
        raw_diffs.append(raw_diff)
        peak_temps.append(th_res.peak_temp_c)
        _report_iteration(step, max_iter, raw_diff, tol_c)

        trace.append(
            ElectroThermalIteration(
                iteration=step,
                peak_temp_c=th_res.peak_temp_c,
                mean_temp_c=th_res.mean_temp_c,
                max_delta_t_c=raw_diff,
                joule_power_w=combined_joule_w,
                max_ir_drop_v=ir_res.max_ir_drop_v,
                ground_joule_power_w=th_res.ground_joule_power_w,
            )
        )

        diverging = (
            len(raw_diffs) >= 4
            and raw_diffs[-1] > raw_diffs[-2] * 1.02
            and raw_diffs[-2] > raw_diffs[-3] * 1.02
            and peak_temps[-1] > peak_temps[-2] > peak_temps[-3]
        )
        if not np.isfinite(th_res.peak_temp_c) or th_res.peak_temp_c > max_safe_temp_c or diverging:
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=False,
                thermal_runaway_risk=True,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=combined_joule_w,
                device_power_w=device_power_w,
                total_power_w=combined_joule_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
                cold_dc=cold_dc,
                extra_rail_ir_results=extra_ir_step,
                return_net=return_net,
            )

        if raw_diff <= tol_c and th_res.boundary_converged:
            _maybe_attach_roi(ir_res, th_res.temperature_c)
            via_report = check_via_currents(ir_res.via_currents, ambient_temp_c=ambient_temp_c)
            return CoupledElectroThermal25DResult(
                converged=True,
                thermal_runaway_risk=False,
                iterations=step,
                ambient_temp_c=float(ambient_temp_c),
                peak_temp_c=th_res.peak_temp_c,
                peak_temp_rise_c=th_res.peak_temp_rise_c,
                joule_power_w=combined_joule_w,
                device_power_w=device_power_w,
                total_power_w=combined_joule_w + device_power_w,
                thermal_result=th_res,
                final_ir_result=ir_res,
                via_check=via_report,
                trace=trace,
                cold_dc=cold_dc,
                extra_rail_ir_results=extra_ir_step,
                return_net=return_net,
            )

        if step == 1:
            temp_field = th_res.temperature_c.copy()
        else:
            temp_field = damping * th_res.temperature_c + (1.0 - damping) * temp_field

    assert last_th is not None
    _maybe_attach_roi(last_ir, last_th.temperature_c)
    via_report = check_via_currents(last_ir.via_currents, ambient_temp_c=ambient_temp_c)
    return CoupledElectroThermal25DResult(
        converged=False,
        thermal_runaway_risk=False,
        iterations=max_iter,
        ambient_temp_c=float(ambient_temp_c),
        peak_temp_c=last_th.peak_temp_c,
        peak_temp_rise_c=last_th.peak_temp_rise_c,
        joule_power_w=last_joule_w,
        device_power_w=device_power_w,
        total_power_w=last_joule_w + device_power_w,
        thermal_result=last_th,
        final_ir_result=last_ir,
        via_check=via_report,
        trace=trace,
        cold_dc=cold_dc,
        extra_rail_ir_results=last_extra_ir,
        return_net=return_net,
    )
