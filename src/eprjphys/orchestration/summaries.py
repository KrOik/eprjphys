"""Compact and HTML views of a solved bundle."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from eprjphys.core.payload import (
    PREC_A,
    PREC_J,
    PREC_MM,
    PREC_MOHM,
    PREC_MV,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    compact_value,
    crossing_sort_key,
    hotspot_sort_key,
    quantize_float,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.orchestration.analysis import BoardAnalysisBundle, _serialize_optional_solver_result
from eprjphys.orchestration.comparison import build_before_after_comparison
from eprjphys.orchestration.patch_apply import generate_patches_for_bundle
from eprjphys.patching.generator import PatchGenerationResult
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    DeviceJunctionTableRow,
    DiffPairTableRow,
    HotspotEntry,
    HtmlReportData,
    ImpedanceTableRow,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
)
from eprjphys.solvers.impedance import BoardImpedanceReport, scan_board_impedance


def bundle_to_compact_dict(
    bundle: BoardAnalysisBundle,
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    ir = bundle.ir_result
    dx_q = quantize_float(ir.dx_mm, PREC_MM)
    dy_q = quantize_float(ir.dy_mm, PREC_MM)

    kept_hotspots, hotspots_omitted = truncate_top_n(
        ir.hotspots,
        top_n,
        sort_key=hotspot_sort_key,
    )
    hotspot_items = [
        {
            "layer": h.layer,
            "x_mm": quantize_float(h.x_mm, PREC_MM),
            "y_mm": quantize_float(h.y_mm, PREC_MM),
            "current_density_a_per_mm2": quantize_float(h.current_density_a_per_mm2, PREC_J),
            "ir_drop_mv": quantize_float(h.ir_drop_mv, PREC_MV),
        }
        for h in kept_hotspots
    ]

    non_ok_vias = [v for v in bundle.via_report.top_overloaded if v.status != "OK"]
    kept_vias, vias_omitted = truncate_top_n(
        non_ok_vias,
        top_n,
        sort_key=via_sort_key,
    )
    via_items: list[dict[str, Any]] = []
    for v in kept_vias:
        v_item: dict[str, Any] = {
            "via_id": v.via_id,
            "x_mm": quantize_float(v.x_mm, PREC_MM),
            "y_mm": quantize_float(v.y_mm, PREC_MM),
            "current_a": quantize_float(v.abs_current_a, PREC_A),
            "utilization": quantize_float(v.utilization, PREC_RATIO),
            "status": v.status,
        }
        if v.field_loss_w is not None:
            v_item["solved_loss_mw"] = v.field_loss_w * 1e3
            v_item["field_connected"] = v.field_connected
        if v.recommended_additional_vias > 0:
            v_item["add_vias"] = int(v.recommended_additional_vias)
        via_items.append(v_item)

    via_block: dict[str, Any] = {
        "passed": bundle.via_report.passed,
        "total_vias": bundle.via_report.total_vias,
        "overloaded_count": bundle.via_report.overloaded_count,
        "warning_count": bundle.via_report.warning_count,
        "max_utilization": quantize_float(bundle.via_report.max_utilization, PREC_RATIO),
        "top_overloaded": via_items,
    }
    if vias_omitted > 0:
        via_block["top_overloaded_omitted"] = vias_omitted
    via_compact = compact_value(
        via_block,
        omit_defaults={
            "total_vias": 0,
            "overloaded_count": 0,
            "warning_count": 0,
            "max_utilization": 0.0,
        },
        keep_keys=frozenset({"passed"}),
    )

    data: dict[str, Any] = {
        "precheck": bundle.precheck,
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "source_refs": sorted(bundle.source_refs),
        "sink_refs": sorted(bundle.sink_refs),
        "voltage_v": quantize_float(bundle.voltage_v, PREC_V),
        "total_current_a": quantize_float(ir.total_current_a, PREC_A),
        "dx_mm": dx_q,
        "solver_used": ir.solver_used,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "sink_avg_ir_drop_mv": quantize_float(ir.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "joule_power_w": quantize_float(ir.joule_power_w, PREC_W),
        "peak_current_density_a_per_mm2": quantize_float(ir.peak_current_density_a_per_mm2, PREC_J),
        "active_cell_count": ir.active_cell_count,
        "island_count": ir.island_count,
        "island_cell_count": ir.island_cell_count,
        "skipped_sinks": sorted(ir.skipped_sinks),
        "top_hotspots": hotspot_items,
        "via_check": via_compact,
    }
    if getattr(ir, "contact_calibration", None) is not None:
        data["contact_calibration"] = ir.contact_calibration
    if ir.balance is not None:
        data["dc_checks"] = {
            "balance_passed": ir.balance.passed,
            "load_complete": not ir.skipped_sinks,
            "max_kcl_ua": ir.balance.max_node_imbalance_a * 1e6,
            "port_error_ua": ir.balance.port_imbalance_a * 1e6,
            "work_error_uw": ir.balance.work_error_w * 1e6,
            "power_map_error_uw": ir.balance.power_map_error_w * 1e6,
            "mesh_check": "local_roi" if getattr(bundle.roi_result, "rois", ()) else "unchecked",
        }
    if dy_q != dx_q:
        data["dy_mm"] = dy_q
    if hotspots_omitted > 0:
        data["top_hotspots_omitted"] = hotspots_omitted

    et_unconverged = bundle.coupled_result is not None and not bundle.coupled_result.converged
    res_val = float(ir.residual_norm)
    if et_unconverged or not math.isfinite(res_val) or abs(res_val) >= 1e-6:
        data["residual_norm"] = quantize_float(res_val, 6)

    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        kept_th, th_omitted = truncate_top_n(
            cr.thermal_result.hotspots,
            top_n,
            sort_key=thermal_hotspot_sort_key,
        )
        et_block: dict[str, Any] = {
            "thermal_scope": "board_with_devices" if cr.device_power_w > 0 else "copper_joule_only",
            "status": "converged" if cr.converged else "unconverged",
            "thermal_basis": bundle.precheck.get("thermal_basis"),
            "trial_label_zh": bundle.precheck.get("trial_label_zh"),
            "converged": cr.converged,
            "boundary_converged": cr.thermal_result.boundary_converged,
            "heat_balance_error_uw": cr.thermal_result.heat_balance_error_w * 1e6,
            "supply_joule_power_w": cr.final_ir_result.joule_power_w,
            "ground_joule_power_w": cr.thermal_result.ground_joule_power_w,
            "joule_power_w": cr.joule_power_w,
            "device_power_w": cr.device_power_w,
            "total_thermal_power_w": cr.total_power_w,
            "ambient_heat_w": cr.thermal_result.ambient_heat_w,
            "clamp_heat_w": sum(cr.thermal_result.clamp_heat_w),
            "thermal_runaway_risk": cr.thermal_runaway_risk,
            "iterations": cr.iterations,
            "ambient_temp_c": quantize_float(cr.ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": quantize_float(cr.peak_temp_c, PREC_TEMP_C),
            "peak_temp_rise_c": quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C),
            "top_thermal_hotspots": [
                {
                    "layer": h.layer,
                    "x_mm": quantize_float(h.x_mm, PREC_MM),
                    "y_mm": quantize_float(h.y_mm, PREC_MM),
                    "temperature_c": quantize_float(h.temperature_c, PREC_TEMP_C),
                    "temp_rise_c": quantize_float(h.temp_rise_c, PREC_TEMP_C),
                }
                for h in kept_th
            ],
        }
        if cr.device_power_w <= 0:
            et_block["thermal_scope_note_zh"] = (
                "当前未注入器件自身耗散功率，温度仅反映本电源轨铜箔焦耳热温升，"
                "不代表芯片实际工作板温或结温。"
            )
        if not cr.converged:
            et_block["warning_zh"] = (
                "电热耦合未收敛，温度和压降仅为迭代值，不能用作稳态结果或通过判据。"
            )
        if th_omitted > 0:
            et_block["top_thermal_hotspots_omitted"] = th_omitted
        dev_results = getattr(cr.thermal_result, "device_results", None) or []
        if dev_results:
            et_block["device_junctions"] = [
                {
                    "refdes": dr.refdes,
                    "layer": dr.layer,
                    "power_w": quantize_float(dr.power_w, PREC_W),
                    "board_temp_c": quantize_float(dr.board_temp_c, PREC_TEMP_C),
                    "junction_temp_c": (
                        quantize_float(dr.junction_temp_c, PREC_TEMP_C)
                        if dr.junction_temp_c is not None
                        else None
                    ),
                    **(
                        {"tj_max_c": quantize_float(dr.tj_max_c, PREC_TEMP_C)}
                        if dr.tj_max_c is not None
                        else {}
                    ),
                    **(
                        {"margin_c": quantize_float(dr.margin_c, PREC_TEMP_C)}
                        if dr.margin_c is not None
                        else {}
                    ),
                    "over_temp": bool(dr.over_temp),
                    "heat_to_board_w": quantize_float(dr.heat_to_board_w, PREC_W),
                    "heat_to_top_w": quantize_float(dr.heat_to_top_w, PREC_W),
                    "heat_to_board_ratio": quantize_float(dr.heat_to_board_ratio, PREC_RATIO),
                    "model_kind": str(dr.model_kind),
                    "network_topology": str(getattr(dr, "network_topology", "legacy_2r")),
                    **(
                        {"case_top_temp_c": quantize_float(dr.case_top_temp_c, PREC_TEMP_C)}
                        if getattr(dr, "case_top_temp_c", None) is not None
                        else {}
                    ),
                    **{
                        k: quantize_float(getattr(dr, k), PREC_W)
                        for k in (
                            "heat_to_epad_w",
                            "heat_to_leads_w",
                            "heat_to_balls_inner_w",
                            "heat_to_balls_outer_w",
                        )
                        if getattr(dr, k, None) is not None
                    },
                    **{
                        k: quantize_float(getattr(dr, k), PREC_TEMP_C)
                        for k in (
                            "psi_jt_implied_c_per_w",
                            "psi_jb_implied_c_per_w",
                            "psi_jt_spec_c_per_w",
                            "psi_jb_spec_c_per_w",
                        )
                        if getattr(dr, k, None) is not None
                    },
                    **(
                        {"energy_balance_rel_err": round(float(dr.energy_balance_rel_err), 6)}
                        if getattr(dr, "energy_balance_rel_err", None) is not None
                        else {}
                    ),
                }
                for dr in dev_results
            ]
            junc_vals = [float(dr.junction_temp_c) for dr in dev_results if dr.junction_temp_c is not None]
            if junc_vals:
                et_block["max_junction_temp_c"] = quantize_float(max(junc_vals), PREC_TEMP_C)
            et_block["over_temp_devices"] = sum(1 for dr in dev_results if dr.over_temp)
        data["electro_thermal"] = compact_value(
            et_block,
            omit_defaults={
                "thermal_runaway_risk": False,
                "ambient_temp_c": 25.0,
                "over_temp_devices": 0,
            },
            keep_keys=frozenset(
                {
                    "converged",
                    "iterations",
                    "peak_temp_c",
                    "peak_temp_rise_c",
                    "device_junctions",
                    "max_junction_temp_c",
                    "over_temp",
                }
            ),
        )

    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        kept_cr, cr_omitted = truncate_top_n(
            rp.crossings,
            top_n,
            sort_key=crossing_sort_key,
        )
        repairs = (
            generate_patches_for_bundle(bundle)
            if any(c.kind.value == "layer_transition" for c in kept_cr)
            else PatchGenerationResult()
        )
        rp_block: dict[str, Any] = {
            "evidence": rp.evidence,
            "scanned_nets": len(rp.scanned_nets),
            "screened_via_escapes": rp.screened_via_escapes,
            "total_crossings": len(rp.crossings),
            "passed": rp.passed,
            "top_crossings": repairs.compact_return_crossings(kept_cr),
        }
        if cr_omitted > 0:
            rp_block["top_crossings_omitted"] = cr_omitted
        data["return_path"] = compact_value(
            rp_block,
            omit_defaults={"scanned_nets": 0},
            keep_keys=frozenset({"passed", "total_crossings", "suggested_stitching_via_mm"}),
        )

    loop_dict = _serialize_optional_solver_result(bundle.loop_ir_result)
    if loop_dict is not None:
        data["loop_ir"] = loop_dict

    roi_dict = _serialize_optional_solver_result(bundle.roi_result)
    if roi_dict is not None:
        data["roi_refinement"] = roi_dict

    if bundle.board.stackup_preset:
        data["stackup_preset"] = bundle.board.stackup_preset

    compact = compact_value(
        data,
        omit_defaults={"island_count": 0, "island_cell_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "stackup_preset",
                "max_ir_drop_mv",
                "sink_avg_ir_drop_mv",
                "effective_resistance_mohm",
                "joule_power_w",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_check",
                "signoff",
                "operating_current_a",
                "roles_confirmed",
                "electro_thermal",
                "return_path",
                "loop_ir",
                "roi_refinement",
                "passed",
                "total_crossings",
                "suggested_stitching_via_mm",
                "converged",
            }
        ),
        float_decimals=6,
    )
    # Preserve null/unrated values and small residuals instead of rounding them to zero.
    if bundle.safe_current_envelope:
        compact["safe_current_envelope"] = bundle.safe_current_envelope
    return compact


def _adaptive_summary(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    """Report the same solved state as the heatmap, not a secondary local estimate."""
    summary: dict[str, Any] = {}
    roi_res = bundle.roi_result
    has_3d = bool(
        roi_res is not None
        and any(getattr(r, "fem_3d_result", None) is not None for r in getattr(roi_res, "rois", ()))
    )
    if getattr(roi_res, "coupled_result", None) is not None or has_3d:
        summary["roi_refinement"] = roi_res.to_summary_dict()
    if getattr(bundle.ir_result, "contact_calibration", None) is not None:
        summary["contact_calibration"] = bundle.ir_result.contact_calibration
    return summary


def build_html_report_data(
    bundle: BoardAnalysisBundle,
    patch_result: PatchGenerationResult | None = None,
    *,
    after_bundle: BoardAnalysisBundle | None = None,
    comparison: BeforeAfterComparison | None = None,
    ambient_temp_c: float = 25.0,
    impedance_report: BoardImpedanceReport | None = None,
) -> HtmlReportData:
    ir = bundle.ir_result
    x_min = float(ir.x_coords_mm[0] - 0.5 * ir.dx_mm)
    x_max = float(ir.x_coords_mm[-1] + 0.5 * ir.dx_mm)
    y_min = float(ir.y_coords_mm[0] - 0.5 * ir.dy_mm)
    y_max = float(ir.y_coords_mm[-1] + 0.5 * ir.dy_mm)

    layers: list[LayerFieldMap] = []
    for idx, layer_name in enumerate(ir.layer_names):
        mask = ir.active_mask[idx]
        ir_drop_mv = np.where(mask, (ir.reference_voltage_v - ir.voltage_v[idx]) * 1e3, np.nan)
        j_map = np.where(mask, ir.current_density_a_per_mm2[idx], np.nan)
        t_rise = (
            bundle.coupled_result.thermal_result.temp_rise_c[idx]
            if bundle.coupled_result is not None
            else None
        )
        layers.append(
            LayerFieldMap(
                layer=layer_name,
                x_min_mm=x_min,
                x_max_mm=x_max,
                y_min_mm=y_min,
                y_max_mm=y_max,
                ir_drop_mv=ir_drop_mv,
                current_density_a_per_mm2=j_map,
                temp_rise_c=t_rise,
            )
        )

    hotspots: list[HotspotEntry] = [
        HotspotEntry(
            rank=h.rank,
            category="Current Density",
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            value=h.current_density_a_per_mm2,
            unit="A/mm^2",
            note=f"IR drop {h.ir_drop_mv:.2f} mV",
        )
        for h in ir.hotspots
    ]
    if bundle.coupled_result is not None:
        for th in bundle.coupled_result.thermal_result.hotspots:
            hotspots.append(
                HotspotEntry(
                    rank=th.rank,
                    category="Thermal",
                    net=bundle.target_net,
                    layer=th.layer,
                    x_mm=th.x_mm,
                    y_mm=th.y_mm,
                    value=th.temp_rise_c,
                    unit="C",
                    note=f"Peak {th.temperature_c:.1f} C",
                )
            )

    via_rows = [
        ViaTableRow(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            temp_rise_c=v.estimated_temp_rise_c,
            status="overloaded" if v.status == "OVERLOAD" else v.status.lower(),
            recommendation=v.recommendation,
        )
        for v in bundle.via_report.top_overloaded
    ]

    positions = patch_result.return_positions() if patch_result is not None else {}
    rp_overlays = (
        [
            ReturnPathOverlay(
                net=c.net,
                layer=c.layer,
                ref_layer=c.ref_layer,
                kind=c.kind.value,
                start_mm=c.start_mm,
                end_mm=c.end_mm,
                length_mm=c.length_mm,
                suggested_stitching_via_mm=positions.get(c.finding_id),
                severity_score=c.severity_score,
                note=c.note,
            )
            for c in bundle.return_path_report.crossings[:50]
        ]
        if bundle.return_path_report is not None
        else []
    )

    resolved_comp = comparison
    if resolved_comp is None and patch_result is not None and after_bundle is not None:
        patch_entries = [
            PatchStatusEntry(
                patch_id=p.patch_id,
                kind=p.kind.value,
                net=p.net,
                layer=p.layer,
                status="applied",
                new_drc_errors=0,
                summary=p.rationale,
            )
            for p in patch_result.patches
        ]
        resolved_comp = build_before_after_comparison(
            bundle,
            after_bundle,
            patch_entries=patch_entries,
            downgrade_advice=list(patch_result.downgrade_advice),
        )

    resolved_imp = impedance_report
    if resolved_imp is None and bundle.return_path_report is not None:
        resolved_imp = scan_board_impedance(bundle.board)

    impedance_rows: list[ImpedanceTableRow] = []
    diff_pair_rows: list[DiffPairTableRow] = []
    if resolved_imp is not None:
        impedance_rows = [
            ImpedanceTableRow(
                net=c.net,
                layer=c.layer,
                topology=c.topology,
                width_mm=c.width_mm,
                z0_ohm=c.z0_ohm,
                target_z0_ohm=c.target_z0_ohm,
                deviation_pct=c.deviation_pct,
                length_mm=c.length_mm,
                delay_ps=c.delay_ps,
                passed=c.passed,
                max_step_ohm=c.max_step_ohm,
                note=c.note,
            )
            for c in resolved_imp.single_ended_checks
        ]
        diff_pair_rows = [
            DiffPairTableRow(
                pair_name=c.pair_name,
                pos_net=c.pos_net,
                neg_net=c.neg_net,
                layer=c.layer,
                width_mm=c.width_mm,
                gap_mm=float(c.gap_mm) if c.gap_mm is not None else float("nan"),
                z_diff_ohm=c.z_diff_ohm,
                target_z_diff_ohm=c.target_z_diff_ohm,
                deviation_pct=c.deviation_pct,
                length_skew_mm=c.length_skew_mm,
                delay_skew_ps=c.delay_skew_ps,
                max_skew_ps=c.max_skew_ps,
                passed=c.passed,
                note=c.note,
            )
            for c in resolved_imp.diff_pair_checks
        ]

    device_junctions: list[DeviceJunctionTableRow] = []
    if bundle.coupled_result is not None:
        raw_dev_res = getattr(bundle.coupled_result.thermal_result, "device_results", None) or []
        device_junctions = [
            DeviceJunctionTableRow(
                refdes=dr.refdes,
                layer=dr.layer,
                power_w=float(dr.power_w),
                board_temp_c=float(dr.board_temp_c),
                junction_temp_c=(
                    float(dr.junction_temp_c)
                    if dr.junction_temp_c is not None
                    else None
                ),
                tj_max_c=float(dr.tj_max_c) if dr.tj_max_c is not None else None,
                margin_c=float(dr.margin_c) if dr.margin_c is not None else None,
                over_temp=bool(dr.over_temp),
                heat_to_board_w=float(dr.heat_to_board_w),
                heat_to_top_w=float(dr.heat_to_top_w),
                heat_to_board_ratio=float(dr.heat_to_board_ratio),
                model_kind=str(dr.model_kind),
                network_topology=str(getattr(dr, "network_topology", "legacy_2r")),
                case_top_temp_c=(
                    float(dr.case_top_temp_c)
                    if getattr(dr, "case_top_temp_c", None) is not None
                    else None
                ),
                heat_to_epad_w=(
                    float(dr.heat_to_epad_w)
                    if getattr(dr, "heat_to_epad_w", None) is not None
                    else None
                ),
                heat_to_leads_w=(
                    float(dr.heat_to_leads_w)
                    if getattr(dr, "heat_to_leads_w", None) is not None
                    else None
                ),
                heat_to_balls_inner_w=(
                    float(dr.heat_to_balls_inner_w)
                    if getattr(dr, "heat_to_balls_inner_w", None) is not None
                    else None
                ),
                heat_to_balls_outer_w=(
                    float(dr.heat_to_balls_outer_w)
                    if getattr(dr, "heat_to_balls_outer_w", None) is not None
                    else None
                ),
                psi_jt_implied_c_per_w=(
                    float(dr.psi_jt_implied_c_per_w)
                    if getattr(dr, "psi_jt_implied_c_per_w", None) is not None
                    else None
                ),
                psi_jb_implied_c_per_w=(
                    float(dr.psi_jb_implied_c_per_w)
                    if getattr(dr, "psi_jb_implied_c_per_w", None) is not None
                    else None
                ),
                psi_jt_spec_c_per_w=(
                    float(dr.psi_jt_spec_c_per_w)
                    if getattr(dr, "psi_jt_spec_c_per_w", None) is not None
                    else None
                ),
                psi_jb_spec_c_per_w=(
                    float(dr.psi_jb_spec_c_per_w)
                    if getattr(dr, "psi_jb_spec_c_per_w", None) is not None
                    else None
                ),
                energy_balance_rel_err=(
                    float(dr.energy_balance_rel_err)
                    if getattr(dr, "energy_balance_rel_err", None) is not None
                    else None
                ),
            )
            for dr in raw_dev_res
        ]

    return HtmlReportData(
        board_name=bundle.board.name,
        layers=layers,
        hotspots=hotspots,
        overloaded_vias=via_rows,
        return_path_overlays=rp_overlays,
        comparison=resolved_comp,
        ambient_temp_c=ambient_temp_c,
        impedance_rows=impedance_rows,
        diff_pair_rows=diff_pair_rows,
        device_junctions=device_junctions,
        parse_warnings=list(bundle.board.parse_warnings),
        adaptive_dc=_adaptive_summary(bundle),
    )
