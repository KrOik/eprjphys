"""Entry points shared by the CLI, the HTTP bridge and MCP."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.base import BoardAdapter
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.adapters.lceda_cli import LcedaCliAdapter, LcedaCliClient, LcedaCliError
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_netlist, dump_power_intent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import summarize_unassigned_copper
from eprjphys.core.payload import (
    PREC_DRC_MM,
    PREC_J,
    PREC_MM,
    PREC_MOHM,
    PREC_MV,
    PREC_PCT,
    PREC_TEMP_C,
    compact_value,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
from eprjphys.core.stackup_presets import (
    apply_stackup_preset,
    detect_stackup_preset,
    list_stackup_presets,
)
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.orchestration.analysis import (
    RAIL_ARGUMENTS,
    SCREENING_ARGUMENTS,
    SOLVE_ARGUMENTS,
    forward_arguments,
    run_board_analysis,
)
from eprjphys.orchestration.board_cache import load_board_cached, resolve_epcb2_file
from eprjphys.orchestration.common import _seal_pipeline_dict, _write_json_result
from eprjphys.orchestration.comparison import _trial_conditions
from eprjphys.orchestration.intent_io import _draft_intent
from eprjphys.orchestration.patch_apply import (
    apply_patches_transactionally,
    build_recommended_rules,
    generate_patches_for_bundle,
)
from eprjphys.orchestration.summaries import (
    _adaptive_summary,
    build_html_report_data,
    bundle_to_compact_dict,
)
from eprjphys.patching.line_edits import is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.report.browser_runtime import inspect_browser_runtime
from eprjphys.report.html_report import write_interactive_html_report
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.benchmark_reference import (
    evaluate_calibration_suite,
    load_reference_bundle_json,
    run_2r_junction_calibration,
    run_dowell_ac_loss_calibration,
    run_electro_thermal_fixed_point_calibration,
    run_jlc_impedance_calibration,
    run_lcorner_conduction_calibration,
    run_proximity_2d_ac_loss_calibration,
    run_skfem_3d_filled_via_calibration,
    run_skfem_3d_thick_copper_calibration,
    run_skfem_busbar_calibration,
    run_straight_trace_refinement_calibration,
    run_thermal_1d_conduction_calibration,
    run_via_barrel_analytical_calibration,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.impedance import (
    calculate_jlc_impedance,
    scan_board_impedance,
    solve_jlc_trace_width,
)


def run_doctor(*, verify_browser: bool = False) -> dict[str, Any]:
    optional_pkgs = ("scikit_fem", "skfem", "pyamg")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    browser = inspect_browser_runtime(verify_launch=verify_browser)
    cli = inspect_lceda_cli()
    cli_block = compact_value(
        {
            "available": cli.available,
            "version": cli.version_text,
            "meets_minimum": cli.meets_minimum,
            "status": cli.note,
        },
        keep_keys=frozenset({"available", "meets_minimum", "status"}),
    )
    return {
        "version": __version__,
        "packages": {
            "numpy": installed["numpy"],
            "playwright": browser.package_installed,
            "pyamg": installed["pyamg"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
        },
        "lceda_cli": cli_block,
        "browser_render": browser.to_doctor_dict(),
    }


_BUILTIN_BENCH_CACHE: tuple[dict[str, Any], bool] | None = None


def _run_builtin_bench() -> tuple[dict[str, Any], bool]:
    """Run the deterministic built-in analytical vs FVM, JLC impedance, and 2R calibration suites."""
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
    jlc_cal = run_jlc_impedance_calibration()
    t2r_cal = run_2r_junction_calibration()
    via_cal = run_via_barrel_analytical_calibration()
    t1d_cal = run_thermal_1d_conduction_calibration()
    straight_cal = run_straight_trace_refinement_calibration()
    lcorner_cal = run_lcorner_conduction_calibration()
    et_cal = run_electro_thermal_fixed_point_calibration()
    overall_passed = bool(
        rel_err_pct <= 5.0
        and et.converged
        and jlc_cal.passed
        and t2r_cal.passed
        and via_cal.passed
        and t1d_cal.passed
        and straight_cal.passed
        and lcorner_cal.passed
        and et_cal.passed
    )

    out: dict[str, Any] = {
        "benchmark": "1oz_straight_trace_50mm_x_2mm_3A",
        "analytical_ir_drop_mv": quantize_float(exact.voltage_drop_v * 1e3, PREC_MV),
        "fvm_ir_drop_mv": quantize_float(fvm.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "relative_error_pct": quantize_float(rel_err_pct, PREC_PCT),
        "electro_thermal_converged": et.converged,
        "electro_thermal_iterations": et.iterations,
        "steady_temp_c": quantize_float(et.steady_temp_c, PREC_TEMP_C),
        "jlc_impedance_calibration": jlc_cal.to_dict(),
        "thermal_2r_calibration": t2r_cal.to_dict(),
        "via_barrel_analytical_calibration": via_cal.to_dict(),
        "thermal_1d_conduction_calibration": t1d_cal.to_dict(),
        "straight_trace_refinement_calibration": straight_cal.to_dict(),
        "lcorner_conduction_calibration": lcorner_cal.to_dict(),
        "electro_thermal_fixed_point_calibration": et_cal.to_dict(),
    }

    try:
        from eprjphys.solvers.fem_25d_tri import calibrate

        tri_mv = calibrate(thickness_m)
        out["tri_p1_ir_drop_mv"] = tri_mv
        out["tri_fvm_difference_mv"] = tri_mv - fvm.sink_avg_ir_drop_v * 1e3
        overall_passed &= bool(abs(tri_mv / exact.voltage_drop_v / 1000 - 1) < 0.05)

        skfem_busbar = run_skfem_busbar_calibration()
        out["skfem_lshape_busbar_calibration"] = skfem_busbar.to_dict()
        overall_passed &= bool(skfem_busbar.passed)

        dowell_cal = run_dowell_ac_loss_calibration()
        out["dowell_multilayer_ac_loss_calibration"] = dowell_cal.to_dict()
        overall_passed &= bool(dowell_cal.passed)

        proximity_cal = run_proximity_2d_ac_loss_calibration()
        out["proximity_2d_pair_ac_loss_calibration"] = proximity_cal.to_dict()
        overall_passed &= bool(proximity_cal.passed)

        thick_cu_cal = run_skfem_3d_thick_copper_calibration()
        out["skfem_3d_thick_copper_calibration"] = thick_cu_cal.to_dict()
        overall_passed &= bool(thick_cu_cal.passed)

        filled_via_cal = run_skfem_3d_filled_via_calibration()
        out["skfem_3d_filled_via_calibration"] = filled_via_cal.to_dict()
        overall_passed &= bool(filled_via_cal.passed)
    except ImportError:
        out["tri_p1_ir_drop_mv"] = None
        out["skfem_lshape_busbar_calibration"] = None
        out["dowell_multilayer_ac_loss_calibration"] = None
        out["proximity_2d_pair_ac_loss_calibration"] = None
        out["skfem_3d_thick_copper_calibration"] = None
        out["skfem_3d_filled_via_calibration"] = None

    return out, overall_passed


def run_bench(
    *,
    reference_json: Path | str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Run the built-in analytical vs FVM, JLC impedance, 2R junction, and optional ref suites."""
    global _BUILTIN_BENCH_CACHE
    if force_refresh or _BUILTIN_BENCH_CACHE is None:
        _BUILTIN_BENCH_CACHE = _run_builtin_bench()

    cached_out, cached_passed = _BUILTIN_BENCH_CACHE
    out = copy.deepcopy(cached_out)
    overall_passed = cached_passed

    if reference_json is not None:
        ref_path = Path(reference_json)
        cases, actuals_by_case = load_reference_bundle_json(ref_path)
        ref_report = evaluate_calibration_suite(cases, actuals_by_case)
        out["reference_calibration"] = ref_report.to_dict()
        overall_passed = overall_passed and bool(ref_report.passed)

    out["passed"] = overall_passed
    return out


def run_draft_intent(input_path: Path, output_yaml: Path) -> dict[str, Any]:
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        net_map = json.loads(input_path.read_text(encoding="utf-8"))
        if not isinstance(net_map, dict):
            raise ValueError("Netlist JSON must map net names to lists of component designators.")
        if isinstance(net_map.get("components"), dict) or "primitive_pins" in net_map:
            from eprjphys.adapters.jlc_schematic import extract_pinout_from_eda_netlist
            from eprjphys.core.intent import draft_power_intent_from_pinout

            intent = draft_power_intent_from_pinout(extract_pinout_from_eda_netlist(net_map))
            source_kind = "jlc_eda_netlist"
        else:
            intent = draft_power_intent_from_netlist(net_map)
            source_kind = "netlist_json"
    else:
        board = load_board_cached(input_path)
        intent = _draft_intent(board, input_path)
        source_kind = "kicad_board" if board.source_eda.startswith("kicad") else "jlc_board"

    dump_power_intent(intent, output_yaml)
    return compact_value(
        {
            "source_kind": source_kind,
            "output": normalize_path_str(output_yaml),
            "rails_drafted": len(intent.rails),
            "inference_coverage": intent.analysis.get("inference", {}).get("coverage"),
            "ground_nets": sorted(intent.ground_nets),
            "unconfirmed_count": intent.unconfirmed_count(),
        },
        keep_keys=frozenset({"source_kind", "output", "rails_drafted", "unconfirmed_count"}),
    )


def list_stackup_presets_summary(
    *,
    layer_count: int | None = None,
    board_thickness_mm: float | None = None,
    outer_copper_oz: float | None = None,
    inner_copper_oz: float | None = None,
    prepreg_family: str | None = None,
    substrate_type: str | None = None,
) -> dict[str, Any]:
    """Return a compact, deterministic listing of published JLCPCB stackup reference presets."""
    presets = list_stackup_presets(
        layer_count=layer_count,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_copper_oz,
        inner_copper_oz=inner_copper_oz,
        prepreg_family=prepreg_family,
        substrate_type=substrate_type,
    )
    items: list[dict[str, Any]] = []
    for p in presets:
        entry: dict[str, Any] = {
            "id": p.id,
            "vendor": p.vendor,
            "layer_count": p.layer_count,
            "board_thickness_mm": quantize_float(p.board_thickness_mm, PREC_MM),
            "outer_copper_oz": p.outer_copper_oz,
            "inner_copper_oz": p.inner_copper_oz,
            "prepreg_family": p.prepreg_family,
            "substrate_type": p.substrate_type,
            "total_thickness_mm": quantize_float(p.total_thickness_mm, PREC_MM),
        }
        if p.aliases:
            entry["aliases"] = list(p.aliases)
        if p.outer_prepreg_thickness_mm is not None:
            entry["outer_prepreg_thickness_mm"] = quantize_float(
                p.outer_prepreg_thickness_mm, PREC_MM
            )
        if p.outer_prepreg_er is not None:
            entry["outer_prepreg_er"] = p.outer_prepreg_er
        items.append(entry)
    return {
        "count": len(items),
        "presets": items,
    }


def run_validate(
    board_path: Path | None = None,
    *,
    with_cli: bool = False,
    stackup_preset: str | None = None,
    list_presets: bool = False,
    layer_count: int | None = None,
) -> dict[str, Any]:
    if list_presets:
        return list_stackup_presets_summary(layer_count=layer_count)
    if board_path is None:
        raise ValueError("board_path is required unless list_presets=True.")
    from eprjphys.solvers.layout_copper import physical_lands

    board = load_board_cached(board_path)
    n_lands = len(physical_lands(board))
    detection = detect_stackup_preset(board)
    if stackup_preset:
        board = apply_stackup_preset(board, stackup_preset)
    bbox = board.bounding_box_mm()
    result: dict[str, Any] = {
        "board_name": board.name,
        "valid_parse": True,
        "copper_layers": len(board.copper_layers()),
        "total_stackup_layers": len(board.stackup),
        "nets": len(board.nets),
        "traces": len(board.traces),
        "unassigned_traces": summarize_unassigned_copper(board).unassigned_traces,
        "vias": len(board.vias),
        "polygons": len(board.polygons),
        "pads": len(board.pads),
        "physical_counts": {
            "lands": n_lands,
            "excluded_pad_records": len(board.pads) - n_lands,
            "routing_vias": sum(not v.is_tht_pad for v in board.vias),
            "through_pad_spans": sum(v.is_tht_pad for v in board.vias),
        },
        "components": len(board.components),
        "keepouts": len(board.keepouts),
        "bounding_box_mm": (
            [quantize_float(v, PREC_MM) for v in bbox] if bbox is not None else None
        ),
        "stackup_detection": detection.to_dict(),
    }
    if board.stackup_preset:
        result["stackup_preset"] = board.stackup_preset
    if Path(board_path).suffix.lower() in {".eprj3", ".epro2"}:
        from eprjphys.adapters.jlc_format_audit import audit_jlc_project_format

        review = audit_jlc_project_format(board_path)
        result["format_audit"] = review.to_compact_dict(top_n=20)
        result["valid_parse"] = review.ok
    if board.parse_warnings:
        result["parse_warnings"] = list(board.parse_warnings)
    epcb2 = resolve_epcb2_file(board_path)
    if with_cli and epcb2 is not None:
        client = LcedaCliClient()
        try:
            fmt = client.validate_format(epcb2, max_problems=10)
            result["cli_format_validation"] = fmt.to_compact_dict(top_n=10)
        except LcedaCliError as exc:
            result["cli_format_validation"] = {
                "ok": False,
                "error": sanitize_error_text(str(exc)),
            }
    return compact_value(
        result,
        omit_defaults={
            "traces": 0,
            "unassigned_traces": 0,
            "vias": 0,
            "polygons": 0,
            "pads": 0,
            "components": 0,
            "keepouts": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "valid_parse",
                "copper_layers",
                "total_stackup_layers",
                "nets",
                "cli_format_validation",
                "stackup_preset",
                "stackup_detection",
                "ok",
            }
        ),
        float_decimals=PREC_MM,
    )


def run_layout_audit(
    board: BoardGeometry, intent: PowerIntent | None = None, *, top_n: int | None = None
) -> dict[str, Any]:
    """One board-wide pass at the output boundary, never once per DC iteration."""
    from eprjphys.report.summary import layout_summary
    from eprjphys.solvers.layout_pitfalls import audit_layout

    return layout_summary(audit_layout(board, intent), top_n=top_n)


def run_analyze(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    convection: str | None = None,
    airflow_m_per_s: float | None = None,
    thermal_env: Any | None = None,
    device_thermal_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    refine_3d_rois: bool = False,
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
    analysis_mode: str = "auto",
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    surface: str = "cli",
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        **forward_arguments(
            locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS, *SCREENING_ARGUMENTS
        ),
        convection=convection,
        airflow_m_per_s=airflow_m_per_s,
        thermal_env=thermal_env,
        device_thermal_overrides=device_thermal_overrides,
    )
    summary = bundle_to_compact_dict(bundle, top_n=top_n)
    if surface == "mcp":
        from eprjphys.patching.semantic_candidates import link_hotspots

        summary.update(_trial_conditions(bundle, dx_mm, kind="baseline_diagnosis"))
        summary["editable_targets"] = link_hotspots(
            bundle.board, bundle.target_net, summary.get("top_hotspots", []), bundle.ir_result
        )
        if not widening_disabled(PatchKind.WIDEN_TRACE):
            summary["editable_candidates_hint"] = (
                "Nearby objects only. Width ranges are trial inputs, "
                "pending clearance and re-solve."
            )
    summary["layout_audit"] = run_layout_audit(bundle.board, bundle.layout_intent, top_n=top_n)
    summary = _seal_pipeline_dict(summary, surface)
    return _write_json_result(summary, out_json, pretty=pretty)


def run_report(
    board_path: Path,
    output_html: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    refine_3d_rois: bool = False,
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    surface: str = "cli",
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path, **forward_arguments(locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS)
    )
    patch_res = generate_patches_for_bundle(bundle)
    imp_report = (
        None
        if skip_return_path
        else scan_board_impedance(bundle.board, top_n=max(int(top_n), 20))
    )
    report_data = build_html_report_data(
        bundle,
        patch_result=patch_res,
        ambient_temp_c=ambient_temp_c,
        impedance_report=imp_report,
    )
    written = write_interactive_html_report(report_data, output_html)
    ir = bundle.ir_result
    compact: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "peak_current_density_a_per_mm2": quantize_float(ir.peak_current_density_a_per_mm2, PREC_J),
        "active_cell_count": ir.active_cell_count,
        "via_passed": bundle.via_report.passed,
        "via_overloaded_count": bundle.via_report.overloaded_count,
        "proposed_patches": len(patch_res.patches),
        "downgrade_advice_count": len(patch_res.downgrade_advice),
        "output_html": normalize_path_str(written),
    }
    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        compact["electro_thermal_converged"] = cr.converged
        compact["peak_temp_c"] = quantize_float(cr.peak_temp_c, PREC_TEMP_C)
        compact["peak_temp_rise_c"] = quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C)
    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        compact["return_path_passed"] = rp.passed
        compact["return_path_crossings"] = len(rp.crossings)
    if imp_report is not None:
        compact["impedance_passed"] = imp_report.passed
        compact["impedance_violations"] = imp_report.violations_count
    adaptive = _adaptive_summary(bundle)
    compact.update(adaptive)
    if bundle.board.parse_warnings:
        compact["parse_warnings"] = list(bundle.board.parse_warnings)
    result = compact_value(
        compact,
        omit_defaults={
            "via_overloaded_count": 0,
            "downgrade_advice_count": 0,
            "return_path_crossings": 0,
            "impedance_violations": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "max_ir_drop_mv",
                "effective_resistance_mohm",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_passed",
                "proposed_patches",
                "output_html",
                "electro_thermal_converged",
                "return_path_passed",
                "impedance_passed",
            }
        ),
        float_decimals=4,
    )
    return _seal_pipeline_dict(result, surface) if adaptive else result


def run_jlc_impedance_calc(
    *,
    width_mm: float | None = None,
    target_ohm: float | None = None,
    differential: bool = False,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    preset_id: str | None = None,
    signal_layer: str | int = 1,
    topology: str | None = None,
    h_mm: float | None = None,
    h2_mm: float | None = None,
    t_mm: float | None = None,
    er: float | None = None,
    include_soldermask: bool = True,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run JLCPCB Impedance Calculator (forward Z0/Zdiff or inverse trace width synthesis)."""
    if width_mm is not None:
        calc_res = calculate_jlc_impedance(
            width_mm=float(width_mm),
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            h_mm=h_mm,
            h2_mm=h2_mm,
            t_mm=t_mm,
            er=er,
            include_soldermask=include_soldermask,
        )
        summary: dict[str, Any] = {
            "calculator_mode": "calculate",
            **calc_res.to_dict(),
        }
    elif target_ohm is not None:
        solved = solve_jlc_trace_width(
            target_ohm=float(target_ohm),
            differential=differential,
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            h_mm=h_mm,
            h2_mm=h2_mm,
            t_mm=t_mm,
            er=er,
            include_soldermask=include_soldermask,
        )
        if solved is None:
            raise ValueError(
                f"Could not synthesize trace width for target {target_ohm} ohm "
                f"(preset={preset_id!r}, differential={differential})."
            )
        summary = {
            "calculator_mode": "synthesize",
            "target_ohm": float(target_ohm),
            **solved.to_dict(),
        }
    else:
        raise ValueError("Provide either width_mm (forward calc) or target_ohm (width synthesis).")

    return _write_json_result(summary, out_json, pretty=pretty)


def run_impedance_scan(
    board_path: Path | str,
    *,
    nets: Sequence[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    stackup_preset: str | None = None,
    auto_detect_stackup: bool = True,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    solver: str = "formula",
    include_fab_band: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run full-board quasi-static SI impedance & differential-pair skew scan."""
    _study_t0_ns = time.perf_counter_ns()
    board = load_board_cached(Path(board_path))
    report = scan_board_impedance(
        board,
        nets=nets,
        default_er=default_er,
        se_target_ohm=se_target_ohm,
        tolerance_pct=tolerance_pct,
        max_skew_ps=max_skew_ps,
        top_n=top_n,
        stackup_preset=stackup_preset,
        auto_detect_stackup=auto_detect_stackup,
        include_soldermask=include_soldermask,
        detect_cpwg=detect_cpwg,
        solver=solver,
        include_fab_band=include_fab_band,
    )
    with contextlib.suppress(Exception):
        from eprjphys.core.telemetry import bucket_count, bucket_rss_mb, get_telemetry_tracker

        _study_ms = max(0.0, (time.perf_counter_ns() - _study_t0_ns) / 1_000_000.0)
        get_telemetry_tracker().track(
            "solver.study",
            surface="solver",
            properties={
                "study": "impedance_scan",
                "solver_backend": str(solver or "formula"),
                "include_fab_band": bool(include_fab_band),
                "detect_cpwg": bool(detect_cpwg),
                "layers_bucket": bucket_count(len(board.layers)),
                "nets_bucket": bucket_count(len(board.nets)),
                "peak_rss_mb_bucket": bucket_rss_mb(),
            },
            duration_ms=_study_ms,
            status="ok",
        )
    summary = report.to_compact_dict(top_n=top_n)
    if board.parse_warnings:
        summary["parse_warnings"] = list(board.parse_warnings)
    return _write_json_result(summary, out_json, pretty=pretty)


def run_patch(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    refine_3d_rois: bool = False,
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    apply: bool = False,
    dry_run: bool | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    adapter: BoardAdapter | LcedaCliAdapter | None = None,
    client: LcedaCliClient | None = None,
    patch_writer: Any | None = None,
    surface: str = "cli",
    selected_patches: Sequence[AdditivePatch] | None = None,
    pcb_index: int | None = None,
) -> dict[str, Any]:
    effective_apply = (not dry_run) if dry_run is not None else bool(apply)
    bundle = run_board_analysis(
        board_path,
        pcb_index=pcb_index,
        **forward_arguments(locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS),
    )

    using_selected = selected_patches is not None and (effective_apply or len(selected_patches) > 0)
    if using_selected:
        assert selected_patches is not None
        validated_selected: list[AdditivePatch] = []
        for item in selected_patches:
            if not isinstance(item, AdditivePatch):
                raise TypeError(
                    f"selected_patches entries must be AdditivePatch, got {type(item)!r}"
                )
            if widening_disabled(item.kind):
                raise ValueError(f"Unsupported patch kind: {item.kind!r}")
            validated_selected.append(item)
        all_patches: list[AdditivePatch] = validated_selected
        kept_patches = list(validated_selected)
        patches_omitted = 0
        kept_downgrades: list[Any] = []
        downgrades_omitted = 0
        downgrade_count = 0
    else:
        patch_res = generate_patches_for_bundle(bundle)
        all_patches = list(patch_res.patches)
        kept_patches, patches_omitted = truncate_top_n(
            patch_res.patches,
            top_n,
            sort_key=lambda p: (p.kind.value, p.net, p.layer, p.patch_id),
        )
        kept_downgrades, downgrades_omitted = truncate_top_n(
            patch_res.downgrade_advice,
            top_n,
            sort_key=lambda d: (
                d.kind.value,
                d.net,
                d.layer,
                quantize_float(d.x_mm, PREC_MM) or 0.0,
                quantize_float(d.y_mm, PREC_MM) or 0.0,
                d.candidate_id,
            ),
        )
        downgrade_count = len(patch_res.downgrade_advice)

    tx_summary = apply_patches_transactionally(
        board_path,
        kept_patches,
        apply=effective_apply,
        top_n=top_n,
        adapter=adapter,
        client=client,
        patch_writer=patch_writer,
        pcb_index=pcb_index,
    )

    result: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "dry_run": tx_summary["dry_run"],
        "applied": tx_summary["applied"],
        "apply_status": tx_summary["apply_status"],
        "proposed_count": len(all_patches),
        "downgrade_count": downgrade_count,
        "patches": [p.to_compact_dict() for p in kept_patches],
        "downgrade_advice": [d.to_compact_dict() for d in kept_downgrades],
        "recommended_rules": build_recommended_rules(
            bundle.board,
            target_net=bundle.target_net,
            current_a=bundle.current_a,
            max_drop_mv=bundle.ir_result.max_ir_drop_v * 1000.0,
            patches=all_patches,
        ),
    }
    if using_selected:
        result["patch_source"] = "selected_patches"
        result["selected_patch_ids"] = [p.patch_id for p in kept_patches]
    adaptive = _adaptive_summary(bundle)
    result.update(adaptive)
    if effective_apply:
        result["applied_count"] = tx_summary.get("applied_count", 0)
        result["rolled_back_count"] = tx_summary.get("rolled_back_count", 0)
        result["failed_count"] = tx_summary.get("failed_count", 0)
        if tx_summary.get("patch_results"):
            result["patch_results"] = tx_summary["patch_results"]
        if tx_summary.get("apply_note"):
            result["apply_note"] = tx_summary["apply_note"]
    if patches_omitted > 0:
        result["patches_omitted"] = patches_omitted
    if downgrades_omitted > 0:
        result["downgrade_omitted"] = downgrades_omitted

    result = compact_value(
        result,
        omit_defaults={"downgrade_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "dry_run",
                "applied",
                "apply_status",
                "proposed_count",
                "applied_count",
                "rolled_back_count",
                "failed_count",
            }
        ),
        float_decimals=PREC_DRC_MM,
    )

    # A route is executable geometry, not a display measurement: preserve
    # exact source anchors and the certified margin across JSON round trips.
    routed = any(is_line_plan(p) for p in kept_patches)
    if surface == "mcp":
        from eprjphys.patching.semantic_candidates import describe_patch

        if not effective_apply:
            result.update(_trial_conditions(
                bundle, dx_mm, geometry="pass" if kept_patches else "skipped"
            ))
        result["patches"] = [describe_patch(bundle.board, p) for p in kept_patches]
    elif routed:
        result["patches"] = [p.to_compact_dict() for p in kept_patches]
    if adaptive or routed or surface == "mcp":
        result = _seal_pipeline_dict(result, surface)
    return _write_json_result(result, out_json, pretty=pretty)
