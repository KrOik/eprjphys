"""Command-line interface for EprjPhys (CLI-first entry point)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli, load_jlc_board
from eprjphys.adapters.lceda_cli import LcedaCliClient, LcedaCliError
from eprjphys.core.intent import (
    PowerIntent,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    write_interactive_html_report,
)
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, solve_dc_ir_from_board
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents


@dataclass(slots=True)
class _BoardAnalysisBundle:
    board: BoardGeometry
    target_net: str
    source_refs: list[str]
    sink_refs: list[str]
    voltage_v: float
    current_a: float
    ir_result: DcIr25DResult
    coupled_result: CoupledElectroThermal25DResult | None
    via_report: ViaCheckReport
    return_path_report: BoardReturnPathReport | None


def _parse_csv_refs(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _resolve_epcb2_file(board_path: Path) -> Path | None:
    if board_path.is_file() and board_path.suffix.lower() == ".epcb2":
        return board_path
    if board_path.is_dir():
        matches = sorted(board_path.rglob("*.epcb2"))
        if matches:
            return matches[0]
    return None


def _pick_default_rail(
    board: BoardGeometry, intent: PowerIntent
) -> tuple[str, list[str], list[str], float, float]:
    """Select the best analyzable power rail with both copper geometry and >=2 unique pad refs."""
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}

    for rail in intent.rails:
        if rail.net not in copper_nets:
            continue
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes))
        if len(pad_refs) < 2:
            continue
        sources = [r for r in rail.source_refs if r in pad_refs] or [pad_refs[0]]
        sinks = [r for r in rail.load_refs if r in pad_refs and r not in sources]
        if not sinks:
            sinks = [r for r in pad_refs if r not in sources]
        if sources and sinks:
            return (
                rail.net,
                sources,
                sinks,
                float(rail.nominal_voltage_v if rail.nominal_voltage_v is not None else 3.3),
                float(rail.max_current_a if rail.max_current_a is not None else 1.0),
            )

    # Fallback: any net with copper and >=2 unique pad refs
    for net_name in sorted(copper_nets):
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes))
        if len(pad_refs) >= 2:
            return net_name, [pad_refs[0]], pad_refs[1:], 3.3, 1.0

    raise ValueError(
        "Could not auto-select a power net with copper geometry and at least two pad references. "
        "Pass --net, --source-refs, and --sink-refs explicitly."
    )


def _resolve_rail_inputs(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
) -> tuple[str, list[str], list[str], float, float]:
    intent = (
        load_power_intent(intent_path)
        if intent_path is not None
        else draft_power_intent_from_board(board)
    )
    if net is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = _pick_default_rail(board, intent)
    else:
        target_net = net
        matching = next((r for r in intent.rails if r.net == net), None)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs]
            if matching is not None
            else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    final_src = source_refs if source_refs else auto_src
    final_snk = sink_refs if sink_refs else auto_snk
    if not final_src or not final_snk:
        raise ValueError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk})."
        )
    return (
        target_net,
        list(final_src),
        list(final_snk),
        float(voltage_v if voltage_v is not None else auto_v),
        float(current_a if current_a is not None else auto_i),
    )


def _run_board_analysis(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
) -> _BoardAnalysisBundle:
    board = load_jlc_board(board_path)
    target_net, srcs, snks, v_src, i_tot = _resolve_rail_inputs(
        board,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
    )

    coupled_res: CoupledElectroThermal25DResult | None = None
    auto_ignore_disconnected = not bool(sink_refs)
    if coupled:
        coupled_res = solve_coupled_electro_thermal_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=v_src,
            total_current_a=i_tot,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=auto_ignore_disconnected,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        ir_res = solve_dc_ir_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=v_src,
            total_current_a=i_tot,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=auto_ignore_disconnected,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=top_n,
        )

    rp_rep = None if skip_return_path else scan_board_return_paths(board)
    return _BoardAnalysisBundle(
        board=board,
        target_net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        voltage_v=v_src,
        current_a=i_tot,
        ir_result=ir_res,
        coupled_result=coupled_res,
        via_report=via_rep,
        return_path_report=rp_rep,
    )


def _generate_patches_for_bundle(bundle: _BoardAnalysisBundle) -> PatchGenerationResult:
    ir_hs = [
        IrDropHotspot(
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in bundle.ir_result.hotspots
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=bundle.target_net,
            )
            for h in bundle.coupled_result.thermal_result.hotspots
        ]
        if bundle.coupled_result is not None
        else []
    )
    ov_vias = [
        OverloadedViaSpec(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
        )
        for v in bundle.via_report.top_overloaded
        if v.status in {"WARNING", "OVERLOAD"}
    ]
    rp_crossings = (
        bundle.return_path_report.crossings if bundle.return_path_report is not None else ()
    )
    return generate_additive_patches(
        bundle.board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_vias,
        return_path_crossings=rp_crossings,
    )


def _bundle_to_compact_dict(
    bundle: _BoardAnalysisBundle,
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    ir = bundle.ir_result
    data: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "source_refs": bundle.source_refs,
        "sink_refs": bundle.sink_refs,
        "voltage_v": round(bundle.voltage_v, 4),
        "total_current_a": round(ir.total_current_a, 4),
        "dx_mm": round(ir.dx_mm, 4),
        "dy_mm": round(ir.dy_mm, 4),
        "solver_used": ir.solver_used,
        "residual_norm": float(ir.residual_norm),
        "max_ir_drop_mv": round(ir.max_ir_drop_v * 1e3, 4),
        "sink_avg_ir_drop_mv": round(ir.sink_avg_ir_drop_v * 1e3, 4),
        "effective_resistance_mohm": round(ir.effective_resistance_ohm * 1e3, 4),
        "joule_power_w": round(ir.joule_power_w, 6),
        "peak_current_density_a_per_mm2": round(ir.peak_current_density_a_per_mm2, 4),
        "active_cell_count": ir.active_cell_count,
        "island_count": ir.island_count,
        "island_cell_count": ir.island_cell_count,
        "skipped_sinks": list(ir.skipped_sinks),
        "top_hotspots": [
            {
                "rank": h.rank,
                "layer": h.layer,
                "x_mm": round(h.x_mm, 3),
                "y_mm": round(h.y_mm, 3),
                "current_density_a_per_mm2": round(h.current_density_a_per_mm2, 4),
                "ir_drop_mv": round(h.ir_drop_mv, 4),
            }
            for h in ir.hotspots[:top_n]
        ],
        "via_check": {
            "total_vias": bundle.via_report.total_vias,
            "overloaded_count": bundle.via_report.overloaded_count,
            "warning_count": bundle.via_report.warning_count,
            "max_utilization": round(bundle.via_report.max_utilization, 4),
            "passed": bundle.via_report.passed,
            "top_overloaded": [
                {
                    "rank": v.rank,
                    "via_id": v.via_id,
                    "x_mm": round(v.x_mm, 3),
                    "y_mm": round(v.y_mm, 3),
                    "current_a": round(v.abs_current_a, 4),
                    "utilization": round(v.utilization, 4),
                    "status": v.status,
                    "recommendation": v.recommendation,
                }
                for v in bundle.via_report.top_overloaded[:top_n]
            ],
        },
    }
    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        data["electro_thermal"] = {
            "converged": cr.converged,
            "thermal_runaway_risk": cr.thermal_runaway_risk,
            "iterations": cr.iterations,
            "ambient_temp_c": cr.ambient_temp_c,
            "peak_temp_c": round(cr.peak_temp_c, 3),
            "peak_temp_rise_c": round(cr.peak_temp_rise_c, 3),
            "top_thermal_hotspots": [
                {
                    "rank": h.rank,
                    "layer": h.layer,
                    "x_mm": round(h.x_mm, 3),
                    "y_mm": round(h.y_mm, 3),
                    "temperature_c": round(h.temperature_c, 3),
                    "temp_rise_c": round(h.temp_rise_c, 3),
                }
                for h in cr.thermal_result.hotspots[:top_n]
            ],
        }
    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        data["return_path"] = {
            "scanned_nets": len(rp.scanned_nets),
            "total_crossings": len(rp.crossings),
            "passed": rp.passed,
            "top_crossings": [
                {
                    "net": c.net,
                    "layer": c.layer,
                    "ref_layer": c.ref_layer,
                    "kind": c.kind.value,
                    "length_mm": round(c.length_mm, 3),
                    "suggested_stitching_via_mm": [
                        round(c.suggested_stitching_via_mm[0], 3),
                        round(c.suggested_stitching_via_mm[1], 3),
                    ],
                }
                for c in rp.crossings[:top_n]
            ],
        }
    return data


def _build_html_report_data(
    bundle: _BoardAnalysisBundle,
    patch_result: PatchGenerationResult | None = None,
    *,
    after_bundle: _BoardAnalysisBundle | None = None,
    ambient_temp_c: float = 25.0,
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
                suggested_stitching_via_mm=c.suggested_stitching_via_mm,
                severity_score=c.severity_score,
                note=c.note,
            )
            for c in bundle.return_path_report.crossings[:50]
        ]
        if bundle.return_path_report is not None
        else []
    )

    comparison: BeforeAfterComparison | None = None
    if patch_result is not None and after_bundle is not None:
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
        before_peak_t = (
            bundle.coupled_result.peak_temp_c if bundle.coupled_result is not None else None
        )
        after_peak_t = (
            after_bundle.coupled_result.peak_temp_c
            if after_bundle.coupled_result is not None
            else None
        )
        before_rp_cnt = (
            len(bundle.return_path_report.crossings)
            if bundle.return_path_report is not None
            else 0
        )
        after_rp_cnt = (
            len(after_bundle.return_path_report.crossings)
            if after_bundle.return_path_report is not None
            else 0
        )
        comparison = BeforeAfterComparison(
            before_max_ir_drop_mv=ir.max_ir_drop_v * 1e3,
            after_max_ir_drop_mv=after_bundle.ir_result.max_ir_drop_v * 1e3,
            before_peak_temp_c=before_peak_t,
            after_peak_temp_c=after_peak_t,
            before_peak_j_a_per_mm2=ir.peak_current_density_a_per_mm2,
            after_peak_j_a_per_mm2=after_bundle.ir_result.peak_current_density_a_per_mm2,
            before_return_crossings=before_rp_cnt,
            after_return_crossings=after_rp_cnt,
            patch_entries=patch_entries,
            downgrade_advice=list(patch_result.downgrade_advice),
        )

    return HtmlReportData(
        board_name=bundle.board.name,
        layers=layers,
        hotspots=hotspots,
        overloaded_vias=via_rows,
        return_path_overlays=rp_overlays,
        comparison=comparison,
        ambient_temp_c=ambient_temp_c,
    )


def _cmd_doctor() -> dict[str, Any]:
    optional_pkgs = ("scikit_fem", "skfem", "pyamg", "pyclipper")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    cli = inspect_lceda_cli()
    return {
        "version": __version__,
        "packages": {
            "numpy": installed["numpy"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "pyamg": installed["pyamg"],
            "pyclipper": installed["pyclipper"],
        },
        "lceda_cli": {
            "available": cli.available,
            "version": cli.version_text,
            "meets_minimum": cli.meets_minimum,
            "note": cli.note,
        },
    }


def _cmd_bench() -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM benchmark."""
    nx, ny = 51, 5
    length_mm, width_mm, current_a = 50.0, 2.0, 3.0
    dx_m = mm_to_m(length_mm) / (nx - 1)
    dy_m = mm_to_m(width_mm) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)
    et = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a,
        r_theta_c_per_w=25.0,
        ambient_temp_c=25.0,
    )

    rel_err_pct = abs(fvm.sink_avg_ir_drop_v - exact.voltage_drop_v) / exact.voltage_drop_v * 100.0
    return {
        "benchmark": "1oz_straight_trace_50mm_x_2mm_3A",
        "analytical_ir_drop_mv": round(exact.voltage_drop_v * 1e3, 4),
        "fvm_ir_drop_mv": round(fvm.sink_avg_ir_drop_v * 1e3, 4),
        "relative_error_pct": round(rel_err_pct, 6),
        "electro_thermal_converged": et.converged,
        "electro_thermal_iterations": et.iterations,
        "steady_temp_c": round(et.steady_temp_c, 3),
    }


def _cmd_draft_intent(input_path: Path, output_yaml: Path) -> dict[str, Any]:
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        net_map = json.loads(input_path.read_text(encoding="utf-8"))
        if not isinstance(net_map, dict):
            raise ValueError("Netlist JSON must map net names to lists of component designators.")
        intent = draft_power_intent_from_netlist(net_map)
        source_kind = "netlist_json"
    else:
        board = load_jlc_board(input_path)
        intent = draft_power_intent_from_board(board)
        source_kind = "jlc_board"

    dump_power_intent(intent, output_yaml)
    return {
        "source_kind": source_kind,
        "output": str(output_yaml),
        "rails_drafted": len(intent.rails),
        "ground_nets": intent.ground_nets,
        "unconfirmed_count": intent.unconfirmed_count(),
    }


def _cmd_validate(board_path: Path, *, with_cli: bool = False) -> dict[str, Any]:
    board = load_jlc_board(board_path)
    bbox = board.bounding_box_mm()
    result: dict[str, Any] = {
        "board_name": board.name,
        "valid_parse": True,
        "copper_layers": len(board.copper_layers()),
        "total_stackup_layers": len(board.stackup),
        "nets": len(board.nets),
        "traces": len(board.traces),
        "vias": len(board.vias),
        "polygons": len(board.polygons),
        "pads": len(board.pads),
        "components": len(board.components),
        "keepouts": len(board.keepouts),
        "bounding_box_mm": [round(v, 3) for v in bbox] if bbox is not None else None,
        "cli_format_validation": None,
    }
    epcb2 = _resolve_epcb2_file(board_path)
    if with_cli and epcb2 is not None:
        client = LcedaCliClient()
        try:
            fmt = client.validate_format(epcb2)
            result["cli_format_validation"] = {
                "valid": fmt.valid,
                "error_count": fmt.error_count,
                "warning_count": fmt.warning_count,
                "file": str(epcb2),
            }
        except LcedaCliError as exc:
            result["cli_format_validation"] = {"valid": False, "error": str(exc)}
    return result


def _cmd_analyze(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
    out_json: Path | None = None,
) -> dict[str, Any]:
    bundle = _run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
    )
    summary = _bundle_to_compact_dict(bundle, top_n=top_n)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        summary["out_json"] = str(out_json)
    return summary


def _cmd_report(
    board_path: Path,
    output_html: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    top_n: int = 10,
) -> dict[str, Any]:
    bundle = _run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
    )
    patch_res = _generate_patches_for_bundle(bundle)
    report_data = _build_html_report_data(
        bundle,
        patch_result=patch_res,
        ambient_temp_c=ambient_temp_c,
    )
    written = write_interactive_html_report(report_data, output_html)
    compact = _bundle_to_compact_dict(bundle, top_n=min(top_n, 5))
    compact["output_html"] = str(written)
    compact["proposed_patches"] = len(patch_res.patches)
    compact["downgrade_advice_count"] = len(patch_res.downgrade_advice)
    return compact


def _cmd_patch(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    apply: bool = False,
    out_json: Path | None = None,
) -> dict[str, Any]:
    bundle = _run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
    )
    patch_res = _generate_patches_for_bundle(bundle)
    result: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "dry_run": not apply,
        "applied": False,
        "apply_status": "dry_run_only" if not apply else "not_applied",
        "proposed_count": len(patch_res.patches),
        "downgrade_count": len(patch_res.downgrade_advice),
        "patches": [
            {
                "patch_id": p.patch_id,
                "kind": p.kind.value,
                "net": p.net,
                "layer": p.layer,
                "params": dict(p.params),
                "rationale": p.rationale,
            }
            for p in patch_res.patches
        ],
        "downgrade_advice": [
            {
                "candidate_id": d.candidate_id,
                "kind": d.kind.value,
                "net": d.net,
                "layer": d.layer,
                "x_mm": round(d.x_mm, 3),
                "y_mm": round(d.y_mm, 3),
                "blocking_reason": d.blocking_reason,
                "advice": d.advice,
            }
            for d in patch_res.downgrade_advice
        ],
    }
    if apply:
        cli_status = inspect_lceda_cli()
        epcb2 = _resolve_epcb2_file(board_path)
        result["applied"] = False
        if not cli_status.available or not cli_status.meets_minimum:
            result["apply_status"] = "blocked_cli_unavailable"
            result["apply_note"] = cli_status.note
        elif epcb2 is None:
            result["apply_status"] = "blocked_non_epcb2_input"
            result["apply_note"] = (
                "Transactional --apply requires an extracted .eprj3 directory or .epcb2 file."
            )
        else:
            result["apply_status"] = "not_applied_preview_only"
            result["apply_note"] = (
                f"No files were modified. Verified lceda-pro {cli_status.version_text} on "
                f"{epcb2.name}; call LcedaCliAdapter.apply_patch_transactionally() for live "
                "transactional execution."
            )

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        result["out_json"] = str(out_json)
    return result


def _add_analysis_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("board", type=Path, help="Input .eprj3 directory, .epro2 ZIP, or .epcb2.")
    parser.add_argument("--net", type=str, default=None, help="Target power net to solve.")
    parser.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    parser.add_argument(
        "--source-refs", type=str, default=None, help="Comma-separated source refs."
    )
    parser.add_argument("--sink-refs", type=str, default=None, help="Comma-separated sink refs.")
    parser.add_argument("--voltage", type=float, default=None, help="Source voltage in Volts.")
    parser.add_argument("--current", type=float, default=None, help="Total sink current in Amps.")
    parser.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
    parser.add_argument(
        "--coupled",
        action="store_true",
        help="Run bidirectional 2.5D electro-thermal coupling.",
    )
    parser.add_argument("--ambient-c", type=float, default=25.0, help="Ambient temperature (C).")
    parser.add_argument(
        "--skip-return-path",
        action="store_true",
        help="Skip full-board high-speed return-path scanning.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eprjphys",
        description="Deterministic board-level electro-thermal and return-path pre-check CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="Print package version.")
    sub.add_parser("doctor", help="Inspect solver stack and lceda-pro CLI availability.")
    sub.add_parser("bench", help="Run built-in analytical vs FVM self-check benchmark.")

    draft = sub.add_parser(
        "draft-intent",
        help="Draft power-intent.yaml from a netlist JSON or JLC .eprj3/.epro2 board.",
    )
    draft.add_argument("input_path", type=Path, help="Input netlist JSON or JLC board path.")
    draft.add_argument("-o", "--output", type=Path, required=True, help="Output YAML path.")

    validate_p = sub.add_parser(
        "validate",
        help="Parse and validate a JLC .eprj3/.epro2/.epcb2 board structure.",
    )
    validate_p.add_argument("board", type=Path, help="Input .eprj3, .epro2, or .epcb2 path.")
    validate_p.add_argument(
        "--with-cli",
        action="store_true",
        help="Also run lceda-pro format validate on .epcb2 if installed.",
    )

    analyze_p = sub.add_parser(
        "analyze",
        help="Run 2.5D DC IR-Drop, via check, optional electro-thermal, and return-path analysis.",
    )
    _add_analysis_args(analyze_p)
    analyze_p.add_argument("--top-n", type=int, default=10, help="Top-N hotspots to report.")
    analyze_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")

    report_p = sub.add_parser(
        "report",
        help="Generate interactive single-file offline HTML heatmap report.",
    )
    _add_analysis_args(report_p)
    report_p.add_argument("-o", "--output", type=Path, required=True, help="Output HTML path.")
    report_p.add_argument("--top-n", type=int, default=10, help="Top-N hotspots to include.")

    patch_p = sub.add_parser(
        "patch",
        help="Generate Shapely-verified free-space additive layout patches (dry-run by default).",
    )
    _add_analysis_args(patch_p)
    patch_p.add_argument(
        "--apply",
        action="store_true",
        help="Check lceda-pro transactional apply readiness (dry-run when omitted).",
    )
    patch_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")

    serve_p = sub.add_parser(
        "serve",
        help="Start the local CORS/PNA HTTP bridge for the native JLC EDA Pro extension.",
    )
    serve_p.add_argument(
        "--host", type=str, default="127.0.0.1", help="Bind host (default: 127.0.0.1)."
    )
    serve_p.add_argument(
        "--port", type=int, default=49620, help="Bind TCP port (default: 49620)."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "version":
            print(__version__)
            return 0
        if args.command == "doctor":
            print(json.dumps(_cmd_doctor(), indent=2, ensure_ascii=False))
            return 0
        if args.command == "bench":
            print(json.dumps(_cmd_bench(), indent=2, ensure_ascii=False))
            return 0
        if args.command == "draft-intent":
            result = _cmd_draft_intent(args.input_path, args.output)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "validate":
            result = _cmd_validate(args.board, with_cli=args.with_cli)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "analyze":
            result = _cmd_analyze(
                args.board,
                net=args.net,
                intent_path=args.intent,
                source_refs=_parse_csv_refs(args.source_refs),
                sink_refs=_parse_csv_refs(args.sink_refs),
                voltage_v=args.voltage,
                current_a=args.current,
                dx_mm=args.dx_mm,
                coupled=args.coupled,
                ambient_temp_c=args.ambient_c,
                skip_return_path=args.skip_return_path,
                top_n=args.top_n,
                out_json=args.out_json,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "report":
            result = _cmd_report(
                args.board,
                args.output,
                net=args.net,
                intent_path=args.intent,
                source_refs=_parse_csv_refs(args.source_refs),
                sink_refs=_parse_csv_refs(args.sink_refs),
                voltage_v=args.voltage,
                current_a=args.current,
                dx_mm=args.dx_mm,
                coupled=args.coupled,
                ambient_temp_c=args.ambient_c,
                skip_return_path=args.skip_return_path,
                top_n=args.top_n,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "patch":
            result = _cmd_patch(
                args.board,
                net=args.net,
                intent_path=args.intent,
                source_refs=_parse_csv_refs(args.source_refs),
                sink_refs=_parse_csv_refs(args.sink_refs),
                voltage_v=args.voltage,
                current_a=args.current,
                dx_mm=args.dx_mm,
                coupled=args.coupled,
                ambient_temp_c=args.ambient_c,
                skip_return_path=args.skip_return_path,
                apply=args.apply,
                out_json=args.out_json,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "serve":
            from eprjphys.server.http_bridge import run_bridge_server

            return run_bridge_server(host=args.host, port=args.port)
        return 1
    except Exception as exc:
        err_payload = {
            "ok": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
        }
        print(json.dumps(err_payload, indent=2, ensure_ascii=False), file=sys.stderr)
        return 1
