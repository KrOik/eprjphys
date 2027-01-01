"""2.5D multi-layer polygon DC IR-Drop solver with vertical via coupling and island detection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import require_assigned_net
from eprjphys.solvers.dc_ir_core import (
    CachedDCIRModel,
    CurrentHotspot,
    DcIr25DResult,
    LayerCopperSpec,
    Point2D,
    TerminalSpec,
    ViaCurrentResult,
    ViaSpec,
    _CachedSpdFactorSolver,
    _extract_top_hotspots,
    _solve_spd_system,
    build_board_layer_specs,
    resolve_board_terminals,
    solve_dc_ir_25d,
)
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig, DcFem3DResult, Roi3DConfig
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.mesh_geometry import (
    board_layer_z_positions_mm,
    coerce_layer_spec,
    coerce_via_spec,
    extract_polygonal,
    iter_geom_parts,
    rasterize_geometry,
    rasterize_part_boxes,
    rasterize_trace_supercover,
    resolve_layer_z_mm,
    terminal_to_mask,
    to_polygon_geom,
    trace_to_polygon,
)
from eprjphys.solvers.roi_zoom import (
    RoiBcMode,
    RoiBox,
    RoiRefinedIrResult,
    RoiSubmodelResult,
    _attach_3d_fem_postpass,
    select_hotspot_rois,
    solve_roi_refined_ir,
)

# Compatibility shims for legacy private geometry imports from dc_ir_25d.
_board_layer_z_positions_mm = board_layer_z_positions_mm
_coerce_layer_spec = coerce_layer_spec
_coerce_via_spec = coerce_via_spec
_extract_polygonal = extract_polygonal
_iter_geom_parts = iter_geom_parts
_rasterize_geometry = rasterize_geometry
_rasterize_part_boxes = rasterize_part_boxes
_rasterize_trace_supercover = rasterize_trace_supercover
_resolve_layer_z_mm = resolve_layer_z_mm
_terminal_to_mask = terminal_to_mask
_to_polygon_geom = to_polygon_geom
_trace_to_polygon = trace_to_polygon


def solve_dc_ir_from_board(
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
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    grid_origin_mm: tuple[float, float] | None = None,
    temp_c: float | np.ndarray = 25.0,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    ignore_disconnected_sinks: bool = False,
    discretization: BoardDiscretization | None = None,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    max_rois: int = 3,
    roi_bc_mode: RoiBcMode = "flux_matched",
    coupled_roi: CoupledRoiConfig | None = None,
    contact_calibration: ContactCalibration | None = None,
    refine_3d_rois: bool = False,
    roi_3d_config: Roi3DConfig | None = None,
    rois: Sequence[RoiBox | tuple[float, float, float, float]] | None = None,
) -> DcIr25DResult:
    """Build multi-layer specs from a BoardGeometry for a target net and run 2.5D DC IR-Drop.

    Supports per-component / per-pin current distribution via `sink_currents` or
    `sink_weights` (gracefully falling back to equal-split across sink pads when
    omitted) and optional 2-level hotspot ROI local refinement (`refine_hotspots=True`).
    """
    require_assigned_net(net)
    model = CachedDCIRModel.from_board(
        discretization=discretization,
        board=board,
        net=net,
        sources=sources,
        sinks=sinks,
        source_refs=source_refs,
        sink_refs=sink_refs,
        v_source=v_source,
        total_current_a=total_current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        bounds_mm=bounds_mm,
        grid_origin_mm=grid_origin_mm,
        subtract_foreign_via_antipads=subtract_foreign_via_antipads,
        antipad_clearance_mm=antipad_clearance_mm,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        max_grid_cells=max_grid_cells,
        auto_coarsen=auto_coarsen,
        solver=solver,
        ignore_disconnected_sinks=ignore_disconnected_sinks,
    )
    if roi_bc_mode == "schur" and coupled_roi is None:
        coupled_roi = CoupledRoiConfig.from_spacing(
            model.dx_mm,
            model.dy_mm,
            roi_dx_mm,
            max_rois=max_rois,
            rois=None if rois is None else tuple(rois),
        )
    res = model.solve_with_temperature(
        temp_c=temp_c, coupled_roi=coupled_roi, contact_calibration=contact_calibration,
    )

    use_3d_roi = bool(refine_3d_rois or roi_3d_config is not None)
    if use_3d_roi and coupled_roi is not None:
        if res.roi_refinement is not None and res.roi_refinement.rois:
            layer_names = tuple(layer.name for layer in board.copper_layers())
            resolved_sources, resolved_sinks, _ = resolve_board_terminals(
                board,
                net,
                sources=sources,
                sinks=sinks,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=v_source,
                total_current_a=total_current_a,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                layer_names=layer_names,
            )
            _attach_3d_fem_postpass(
                board=board,
                net=net,
                ref_result=res,
                roi_refinement=res.roi_refinement,
                resolved_sources=resolved_sources,
                resolved_sinks=resolved_sinks,
                temp_c=temp_c,
                subtract_foreign_via_antipads=subtract_foreign_via_antipads,
                antipad_clearance_mm=antipad_clearance_mm,
                default_board_thickness_mm=default_board_thickness_mm,
                dx_fine_mm=roi_dx_mm,
                roi_3d_config=roi_3d_config,
            )
        else:
            res.roi_refinement = solve_roi_refined_ir(
                board=board,
                net=net,
                coarse_result=res,
                sources=sources,
                sinks=sinks,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=v_source,
                total_current_a=total_current_a,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                dx_coarse_mm=res.dx_mm,
                dy_coarse_mm=res.dy_mm,
                dx_fine_mm=roi_dx_mm,
                rois=rois if rois is not None else coupled_roi.rois,
                max_rois=max_rois,
                temp_c=temp_c,
                subtract_foreign_via_antipads=subtract_foreign_via_antipads,
                antipad_clearance_mm=antipad_clearance_mm,
                default_board_thickness_mm=default_board_thickness_mm,
                top_n_hotspots=top_n_hotspots,
                max_grid_cells=max_grid_cells,
                auto_coarsen=False,
                solver=solver,
                ignore_disconnected_sinks=ignore_disconnected_sinks,
                bc_mode="flux_matched",
                use_3d_fem=True,
                roi_3d_config=roi_3d_config,
            )
    elif (refine_hotspots or use_3d_roi) and coupled_roi is None:
        if contact_calibration:
            raise ValueError("Calibrated ROI requires roi_bc_mode='schur'.")
        res.roi_refinement = solve_roi_refined_ir(
            board=board,
            net=net,
            coarse_result=res,
            sources=sources,
            sinks=sinks,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=v_source,
            total_current_a=total_current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            dx_coarse_mm=res.dx_mm,
            dy_coarse_mm=res.dy_mm,
            dx_fine_mm=roi_dx_mm,
            rois=rois,
            max_rois=max_rois,
            temp_c=temp_c,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
            bc_mode=roi_bc_mode,
            use_3d_fem=use_3d_roi,
            roi_3d_config=roi_3d_config,
        )
    return res


__all__ = [
    "CachedDCIRModel",
    "CoupledRoiConfig",
    "ContactCalibration",
    "CurrentHotspot",
    "DcFem3DResult",
    "DcIr25DResult",
    "LayerCopperSpec",
    "Point2D",
    "Roi3DConfig",
    "RoiBcMode",
    "RoiBox",
    "RoiRefinedIrResult",
    "RoiSubmodelResult",
    "TerminalSpec",
    "ViaCurrentResult",
    "ViaSpec",
    "_CachedSpdFactorSolver",
    "_board_layer_z_positions_mm",
    "_coerce_layer_spec",
    "_coerce_via_spec",
    "_extract_polygonal",
    "_extract_top_hotspots",
    "_iter_geom_parts",
    "_rasterize_geometry",
    "_rasterize_part_boxes",
    "_rasterize_trace_supercover",
    "_resolve_layer_z_mm",
    "_solve_spd_system",
    "_terminal_to_mask",
    "_to_polygon_geom",
    "_trace_to_polygon",
    "build_board_layer_specs",
    "resolve_board_terminals",
    "select_hotspot_rois",
    "solve_dc_ir_25d",
    "solve_dc_ir_from_board",
    "solve_roi_refined_ir",
]
