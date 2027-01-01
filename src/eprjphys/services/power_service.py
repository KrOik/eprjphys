"""Transport-agnostic power integrity, DC IR-drop, electro-thermal, PDN, and via services."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import base64
import binascii
import math
import tempfile
import numpy as np
import shapely
from eprjphys.core.payload import dumps_canonical, normalize_path_str

from eprjphys import pipeline
from eprjphys.core import build_info as build_info_mod
from eprjphys.core.dc_precheck import screening_options
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.orchestration.board_cache import load_board_cached as load_board
from eprjphys.orchestration.board_studies import file_study
from eprjphys.orchestration.project_cache import Project
from eprjphys.services.board_service import run_probe, validate_output_path
from eprjphys.services.pipeline_dispatch import call_supported



class OcpNotInstalledError(RuntimeError):
    """Raised when STEP B-Rep parsing is requested without optional OCP installed."""

    error_code = "OCP_NOT_INSTALLED"
    install_hint = "pip install cadquery-ocp-novtk"

def run_power_solve(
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
    thermal_env: Mapping[str, Any] | None = None,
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
    surface: str = "mcp",
    **limits: float,
) -> dict[str, Any]:
    """Solve 2.5D DC IR drop, via current sharing, coupled electro-thermal, and return paths."""
    return call_supported(
        pipeline.run_analyze,
        board_path,
        surface=surface,
        **screening_options(limits),
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        convection=convection,
        airflow_m_per_s=airflow_m_per_s,
        thermal_env=dict(thermal_env) if thermal_env is not None else None,
        device_thermal_overrides=(
            {str(k): dict(v) for k, v in device_thermal_overrides.items()}
            if device_thermal_overrides is not None
            else None
        ),
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        refine_3d_rois=refine_3d_rois,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        stackup_preset=stackup_preset,
        top_n=top_n,
        out_json=out_json,
        pretty=pretty,
    )


run_analyze = run_power_solve


def run_power_heatmap(
    board_path: Path,
    output_html: Path | str,
    *,
    allowed_output_roots: tuple[Path, ...] | None = None,
    validate_path: bool = True,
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
    surface: str = "mcp",
) -> dict[str, Any]:
    """Render an offline interactive HTML heatmap report and return compact KPIs."""
    out_html_path = (
        validate_output_path(
            output_html,
            allowed_suffixes=(".html", ".htm"),
            allowed_roots=allowed_output_roots,
        )
        if validate_path
        else Path(output_html)
    )
    return call_supported(
        pipeline.run_report,
        board_path,
        out_html_path,
        surface=surface,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        refine_3d_rois=refine_3d_rois,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        stackup_preset=stackup_preset,
        top_n=top_n,
    )


run_report = run_power_heatmap


def run_power_pdntarget(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Compare each power load's PDN impedance curve against its target mask."""
    merged_cfg = dict(config or {})
    if nets is not None:
        merged_cfg["nets"] = list(nets)
    return file_study(
        board_path,
        action="pdntarget",
        config=merged_cfg,
        intent_path=intent_path,
        surface=surface,
    )


def run_power_zprofile(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Sweep differential PDN impedance Z(f) and transient load-step droop."""
    return pipeline.run_integrity(
        board_path,
        "zprofile",
        intent_path=str(intent_path) if intent_path is not None else None,
        config=dict(config) if config is not None else None,
    )


def run_power_margins(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate two-sided static + dynamic voltage tolerance budgets across rails."""
    return pipeline.run_integrity(
        board_path,
        "margins",
        intent_path=str(intent_path) if intent_path is not None else None,
        config=dict(config) if config is not None else None,
    )


def run_power_crosstalk(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze switching converter noise coupling into victim signal receivers."""
    return pipeline.run_integrity(
        board_path,
        "crosstalk",
        intent_path=str(intent_path) if intent_path is not None else None,
        config=dict(config) if config is not None else None,
    )


def run_power_triage(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    surface: str = "mcp",
    **limits: float,
) -> dict[str, Any]:
    """Scan all candidate power rails on a board and rank them worst-first."""
    report = call_supported(
        pipeline.scan_all_rails,
        board_path,
        **screening_options(limits),
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    if hasattr(report, "to_dict"):
        return call_supported(report.to_dict, surface=surface)
    return dict(report)


run_scan_rails = run_power_triage


def run_field_preview(
    board_path: Path,
    *,
    dc: bool,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
    intent_path: Path | None = None,
) -> dict[str, Any]:
    """Execute read-only DC via/copper or AC return-loop / joint-synthesis field preview."""
    from eprjphys.orchestration.bridge_cache import CachedBoardEntry
    from eprjphys.orchestration.bridge_studies import (
        preview_dc_via,
        preview_return,
    )

    cfg_input = {} if config is None else config
    if not isinstance(cfg_input, Mapping) or "patch_ids" in cfg_input or "board_token" in cfg_input:
        raise ValueError("Provide a configuration object with explicit edits, without session IDs.")
    clean_cfg = dict(cfg_input)
    nested_path = clean_cfg.pop("intent_path", None)
    if intent_path is None and nested_path is not None:
        if not isinstance(nested_path, str) or not nested_path.strip():
            raise ValueError("config.intent_path must be a path to a power intent YAML.")
        intent_path = Path(nested_path)

    board = load_board(board_path)
    draft = draft_power_intent_from_board(board)
    intent = load_power_intent(intent_path) if intent_path else draft
    entry = CachedBoardEntry(
        "",
        board_path.name,
        board,
        intent,
        draft_intent=draft,
        intent_source="intent_file" if intent_path else "auto_draft",
    )
    result = preview_dc_via(entry, clean_cfg) if dc else preview_return(entry, clean_cfg)
    result.pop("board_token", None)
    return maybe_seal_structured_dict(
        result,
        surface=surface,
        build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
    )


def run_power_viastudy(
    board_path: Path,
    *,
    config: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Preview DC drop, Joule loss, via current sharing, or joint synthesis on a rail."""
    return run_field_preview(
        board_path,
        dc=True,
        config=config,
        surface=surface,
        intent_path=intent_path,
    )


def run_power_resistance(
    board_path: Path,
    options: Mapping[str, Any],
    *,
    project: Project | None = None,
    after_project: Project | None = None,
    response_detail: str = "compact",
    compact_comparisons: bool = False,
) -> tuple[dict[str, Any], Project]:
    """Solve fixed-pad DC copper resistance and voltage drop on saved PCB copper."""
    return run_probe(
        "resistance",
        board_path,
        options,
        project=project,
        after_project=after_project,
        detail=response_detail,
        compact_comparisons=compact_comparisons,
    )


def _thermal_board(board_path: Path, intent_path: Path | None):
    from eprjphys.core.stackup_presets import apply_stackup_preset

    board = load_board(board_path)
    intent = load_power_intent(intent_path) if intent_path is not None else None
    preset = intent.stackup_preset if intent else None
    if preset and board.stackup_preset != preset:
        board = apply_stackup_preset(board, preset)
    return board, intent


def run_power_thermal_catalog(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """List components, enabled heat inputs, provenance and optional thermal data."""
    from eprjphys.orchestration.thermal_study import thermal_catalog

    board, intent = _thermal_board(board_path, intent_path)
    cat = thermal_catalog(board, intent=intent, source_path=board_path)
    payload = {
        "board_name": board.name,
        **cat,
    }
    return maybe_seal_structured_dict(
        payload,
        surface=surface,
        build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
    )


def run_power_thermal_solve(
    board_path: Path,
    data: Mapping[str, Any],
    *,
    intent_path: Path | None = None,
    include_fields: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Spread selected heat sources into the board and solve the steady thermal field."""
    from eprjphys.orchestration.board_cache import compute_geometry_hash
    from eprjphys.orchestration.intent_io import resolve_rail_inputs
    from eprjphys.orchestration.thermal_inputs import joule_inputs, thermal_options
    from eprjphys.orchestration.thermal_study import (
        THERMAL_MESH_MAX_CELLS,
        cached_thermal_trial,
        resolve_pinout_for_board,
        thermal_catalog,
    )
    from eprjphys.solvers.mesh_25d import BoardDiscretization

    board, intent = _thermal_board(board_path, intent_path)
    pinout = resolve_pinout_for_board(board, source_path=board_path)
    trial_data = thermal_options(
        data, intent, lambda: thermal_catalog(board, pinout=pinout, intent=intent)
    )
    dc: dict[str, Any] | None = None
    if trial_data.get("joule") is True:
        rail_intent = intent or draft_power_intent_from_board(board)
        terminals = resolve_rail_inputs(
            board,
            intent=rail_intent,
            net=trial_data["net"],
            current_a=trial_data["current_a"],
            voltage_v=trial_data.get("voltage_v"),
            source_refs=trial_data.get("source_refs"),
            sink_refs=trial_data.get("sink_refs"),
        )
        dc = joule_inputs(board, trial_data, terminals, rail_intent.get_rail(terminals[0]))

    mesh_cap = THERMAL_MESH_MAX_CELLS if dc is None else 500_000

    def _get_grid(pitch: float):
        return BoardDiscretization(board, pitch, max_grid_cells=mesh_cap)

    geom_hash = compute_geometry_hash(board)
    result = cached_thermal_trial(
        board,
        trial_data,
        _get_grid,
        dc=dc,
        geometry_hash=geom_hash,
        pinout=pinout,
        intent=intent,
    )
    out: dict[str, Any] = {"board_name": board.name, **result}
    if not include_fields:
        out.pop("fields", None)
        out.pop("solid_voxels", None)
        if isinstance(out.get("transient"), dict) and isinstance(
            out["transient"].get("snapshots"), list
        ):
            out["transient"] = {
                **out["transient"],
                "snapshots": [
                    {k: v for k, v in snap.items() if k not in ("fields", "solid_voxels")}
                    for snap in out["transient"]["snapshots"]
                ],
            }
    return maybe_seal_structured_dict(
        out,
        surface=surface,
        build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
    )


def run_power_ac_loss(
    *,
    width_mm: float | None = None,
    thickness_mm: float = 0.035,
    gap_mm: float | None = None,
    partner_width_mm: float | None = None,
    partner_thickness_mm: float | None = None,
    partner_z_mm: float = 0.0,
    undercut_mm: float = 0.0,
    current_a: float = 1.0,
    current_polarity: str = "opposite",
    conductors: Sequence[Mapping[str, Any]] | None = None,
    frequencies_hz: Sequence[float] | None = None,
    temp_c: float = 25.0,
    roughness: str = "smooth",
    roughness_model: str = "huray",
    rq_um: float | None = None,
    boundary_mode: str = "open",
    element_order: int = 2,
    min_skin_layers: int = 3,
    include_fields: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Solve 2D MQS eddy-current AC copper loss for a single trace, pair, or multi-layer stack."""
    from eprjphys.solvers.xs_ac_loss import (
        ConductorRect2D,
        CrossSectionACStack,
        solve_cross_section_ac_loss,
    )

    freqs = list(frequencies_hz) if frequencies_hz is not None else [1.0e5, 1.0e6, 5.0e6, 1.0e7]
    if conductors is not None:
        if not conductors:
            raise ValueError("conductors must contain at least one conductor.")
        cond_objs = []
        for idx, item in enumerate(conductors):
            c_re = float(item.get("current_a", item.get("current_a_re", 0.0)))
            c_im = float(item.get("current_a_im", 0.0))
            cond_objs.append(
                ConductorRect2D(
                    x_min_mm=float(item["x_min_mm"]),
                    x_max_mm=float(item["x_max_mm"]),
                    z_min_mm=float(item["z_min_mm"]),
                    z_max_mm=float(item["z_max_mm"]),
                    name=str(item.get("name") or f"C{idx + 1}"),
                    undercut_mm=float(item.get("undercut_mm", undercut_mm)),
                    sigma_s_per_m=(
                        float(item["sigma_s_per_m"])
                        if item.get("sigma_s_per_m") is not None
                        else None
                    ),
                    current_a=complex(c_re, c_im),
                )
            )
    else:
        if width_mm is None or width_mm <= 0.0:
            raise ValueError("Provide either conductors or a positive width_mm.")
        if current_polarity not in ("opposite", "same"):
            raise ValueError("current_polarity must be 'opposite' or 'same'.")
        c1 = ConductorRect2D(
            x_min_mm=-0.5 * width_mm,
            x_max_mm=0.5 * width_mm,
            z_min_mm=0.0,
            z_max_mm=float(thickness_mm),
            name="trace_1",
            undercut_mm=float(undercut_mm),
            current_a=float(current_a),
        )
        cond_objs = [c1]
        if gap_mm is not None:
            w2 = float(partner_width_mm) if partner_width_mm is not None else float(width_mm)
            t2 = float(partner_thickness_mm) if partner_thickness_mm is not None else float(thickness_mm)
            x2_lo = 0.5 * width_mm + float(gap_mm)
            sign = -1.0 if current_polarity == "opposite" else 1.0
            cond_objs.append(
                ConductorRect2D(
                    x_min_mm=x2_lo,
                    x_max_mm=x2_lo + w2,
                    z_min_mm=float(partner_z_mm),
                    z_max_mm=float(partner_z_mm) + t2,
                    name="trace_2",
                    undercut_mm=float(undercut_mm),
                    current_a=sign * float(current_a),
                )
            )

    stack = CrossSectionACStack(
        conductors=tuple(cond_objs),
        temp_c=float(temp_c),
        roughness=str(roughness),
        roughness_model=str(roughness_model),
        rq_um=float(rq_um) if rq_um is not None else None,
        boundary_mode=boundary_mode,  # type: ignore[arg-type]
        element_order=int(element_order),  # type: ignore[arg-type]
        min_skin_layers=int(min_skin_layers),
    )
    res = solve_cross_section_ac_loss(stack, freqs, include_fields=include_fields)
    out: dict[str, Any] = {"ok": True, **res.to_dict()}
    return maybe_seal_structured_dict(
        out,
        surface=surface,
        build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
    )


def _resolve_or_solve_thermal_volume(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    volume_key: str | None = None,
) -> tuple[str, dict[str, Any]]:
    from eprjphys.orchestration.board_cache import compute_geometry_hash
    from eprjphys.orchestration.thermal_inputs import thermal_options
    from eprjphys.orchestration.thermal_study import (
        cached_thermal_catalog,
        compute_thermal_scenario_key,
        resolve_cached_thermal_volume,
        resolve_pinout_for_board,
    )

    board, intent = _thermal_board(board_path, intent_path)
    geom_hash = compute_geometry_hash(board)
    clean_vk = volume_key.strip() if isinstance(volume_key, str) and volume_key.strip() else None
    if volume_key is not None and clean_vk is None:
        raise ValueError("volume_key 必须为非空字符串。")
    if clean_vk is not None:
        vol = resolve_cached_thermal_volume(geom_hash, volume_key=clean_vk)
        if vol is None:
            raise ValueError(
                f"未找到指定的 thermal volume_key ({clean_vk!r})，缓存可能已过期或不存在，请先运行 thermal_solve。"
            )
        return board.name, vol
    pinout = resolve_pinout_for_board(board, source_path=board_path)
    trial_data = thermal_options(
        {},
        intent,
        lambda: cached_thermal_catalog(
            board,
            geometry_hash=geom_hash,
            pinout=pinout,
            intent=intent,
        ),
    )
    scenario_key = compute_thermal_scenario_key(
        board,
        trial_data,
        dc=None,
        geometry_hash=geom_hash,
        pinout=pinout,
        intent=intent,
    )
    vol = resolve_cached_thermal_volume(geom_hash, scenario_key=scenario_key)
    if vol is None:
        run_power_thermal_solve(
            board_path,
            {},
            intent_path=intent_path,
            include_fields=False,
            surface="mcp",
        )
        vol = resolve_cached_thermal_volume(geom_hash, scenario_key=scenario_key)
    if vol is None:
        raise ValueError("未能从缓存中获取多层热分析结果，请先运行 thermal_solve。")
    return board.name, vol


def run_power_probe_point(
    board_path: Path,
    *,
    x_mm: float,
    y_mm: float,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
    volume_key: str | None = None,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Query interpolated temperatures through PCB layers, 3D solids, or transient snapshots at (x_mm, y_mm[, z_mm])."""
    from eprjphys.orchestration.thermal_study import thermal_probe_point

    board_name, vol = _resolve_or_solve_thermal_volume(
        board_path, intent_path=intent_path, volume_key=volume_key
    )
    res = thermal_probe_point(
        vol, x_mm, y_mm, z_mm=z_mm, time_s=time_s, snapshot_index=snapshot_index
    )
    return {"board_name": board_name, **res}


def run_power_line_profile(
    board_path: Path,
    *,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    layer: str | None = None,
    n_samples: int = 64,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
    volume_key: str | None = None,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Query a 1D temperature line profile along (x0, y0) -> (x1, y1)."""
    from eprjphys.orchestration.thermal_study import thermal_line_profile

    board_name, vol = _resolve_or_solve_thermal_volume(
        board_path, intent_path=intent_path, volume_key=volume_key
    )
    res = thermal_line_profile(
        vol,
        x0_mm,
        y0_mm,
        x1_mm,
        y1_mm,
        layer=layer,
        n_samples=n_samples,
        z_mm=z_mm,
        time_s=time_s,
        snapshot_index=snapshot_index,
    )
    return {"board_name": board_name, **res}


def run_power_cross_section(
    board_path: Path,
    *,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    n_samples: int = 32,
    z_mm: float | None = None,
    time_s: float | None = None,
    snapshot_index: int | None = None,
    volume_key: str | None = None,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Query a 2D T(s, z) cross-section slice along (x0, y0) -> (x1, y1) across all layers and 3D solids."""
    from eprjphys.orchestration.thermal_study import thermal_cross_section

    board_name, vol = _resolve_or_solve_thermal_volume(
        board_path, intent_path=intent_path, volume_key=volume_key
    )
    res = thermal_cross_section(
        vol,
        x0_mm,
        y0_mm,
        x1_mm,
        y1_mm,
        n_samples=n_samples,
        z_mm=z_mm,
        time_s=time_s,
        snapshot_index=snapshot_index,
    )
    return {"board_name": board_name, **res}


__all__ = [
    "OcpNotInstalledError",
    "SolverCancelledError",
    "recompute_power_multiphysics_case",
    "run_analyze",
    "run_field_preview",
    "run_power_ac_loss",
    "run_power_cross_section",
    "run_power_crosstalk",
    "run_power_heatmap",
    "run_power_line_profile",
    "run_power_margins",
    "run_power_multiphysics",
    "run_power_pdntarget",
    "run_power_probe_point",
    "run_power_resistance",
    "run_power_solve",
    "run_power_thermal_catalog",
    "run_power_thermal_solve",
    "run_power_triage",
    "run_power_viastudy",
    "run_power_zprofile",
    "run_report",
    "run_scan_rails",
]




def _seal_power_payload(payload: dict[str, Any], *, surface: str) -> dict[str, Any]:
    return maybe_seal_structured_dict(
        payload,
        surface=surface,
        build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
    )


def _write_out_json(out: dict[str, Any], out_json: Path | None, *, pretty: bool) -> None:
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(out, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        out["out_json"] = normalize_path_str(out_json)


def run_power_via_3d_on_board(
    board: Any,
    *,
    via_index: int | None = None,
    net: str | None = None,
    assumed_plating_um: float | None = None,
    assumed_barrel_s_m: float = 5.8e7,
    assume_nominal_copper: bool = False,
    current_a: float | None = None,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None = None,
    levels: Sequence[int] = (1, 2, 4),
    assumed_contact_rho_ohm_m2: float | Sequence[float] | Mapping[int, float] = 0.0,
    unconnected_inner_pads: str = "antipad",
    assumed_fill_sigma_s_per_m: float | None = None,
    assumed_fill_k_w_per_mk: float | None = None,
    coupled_thermal: bool = False,
    thermal_model: str = "network",
    pulse_duration_ms: float | None = None,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 10.0,
    fields: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run multilayer 3D via conduction (+ optional self-heating/pulse) FEM on a loaded board."""
    from eprjphys.solvers.via_fem_3d import (
        MultilayerViaSection,
        ViaLayerConfig,
        board_via_study_multilayer,
        solve_multilayer_via_pulse_3d,
    )

    if via_index is None:
        candidates = [
            idx
            for idx, v in enumerate(board.vias)
            if not v.is_tht_pad and (net is None or v.net == net)
        ]
        if not candidates:
            target = f" on net {net!r}" if net else ""
            raise ValueError(f"No non-THT via found{target}.")
        eff_index = candidates[0]
    else:
        eff_index = int(via_index)
        if not 0 <= eff_index < len(board.vias):
            raise ValueError(f"via_index {eff_index} out of range (0..{len(board.vias) - 1}).")

    eff_net = net.strip() if isinstance(net, str) and net.strip() else board.vias[eff_index].net
    eff_current = (
        1.0
        if (current_a is None and port_currents_a is None and port_voltages_v is None)
        else current_a
    )
    res = board_via_study_multilayer(
        board,
        via_index=eff_index,
        net=eff_net,
        assumed_plating_um=assumed_plating_um,
        assumed_barrel_s_m=float(assumed_barrel_s_m),
        assume_nominal_copper=bool(assume_nominal_copper),
        current_a=eff_current,
        port_currents_a=port_currents_a,
        port_voltages_v=port_voltages_v,
        levels=tuple(int(n) for n in levels),
        assumed_contact_rho_ohm_m2=assumed_contact_rho_ohm_m2,
        unconnected_inner_pads=unconnected_inner_pads,  # type: ignore[arg-type]
        assumed_fill_sigma_s_per_m=assumed_fill_sigma_s_per_m,
        assumed_fill_k_w_per_mk=assumed_fill_k_w_per_mk,
        coupled_thermal=bool(coupled_thermal),
        thermal_model=thermal_model,  # type: ignore[arg-type]
        ambient_temp_c=float(ambient_temp_c),
        h_conv_w_per_m2k=float(h_conv_w_per_m2k),
        thermal_outer_radius_mm=float(thermal_outer_radius_mm),
        fields=bool(fields),
    )
    extra: dict[str, Any] = {}
    if pulse_duration_ms is not None:
        v = board.vias[eff_index]
        cu_layers = sorted(board.copper_layers(), key=lambda layer: layer.index)
        stack_sorted = sorted(board.stackup, key=lambda layer: layer.index)
        gaps_mm = []
        for ci in range(len(cu_layers) - 1):
            pa = stack_sorted.index(cu_layers[ci])
            pb = stack_sorted.index(cu_layers[ci + 1])
            gaps_mm.append(sum(l_d.thickness_m for l_d in stack_sorted[pa + 1 : pb]) * 1e3)
        plating_mm = (
            float(assumed_plating_um) * 1e-3
            if assumed_plating_um is not None
            else float(v.plating_m) * 1e3
        )
        cu_names = [layer.name for layer in cu_layers]
        ia = cu_names.index(v.start_layer)
        ib = cu_names.index(v.end_layer)
        s_idx, e_idx = min(ia, ib), max(ia, ib)
        layer_cfgs = tuple(
            ViaLayerConfig(
                name=layer.name,
                thickness_mm=layer.thickness_m * 1e3,
                foil_s_m=float(assumed_barrel_s_m),
                has_pad=s_idx <= li <= e_idx,
                full_plane=li in (s_idx, e_idx),
            )
            for li, layer in enumerate(cu_layers)
        )
        sec = MultilayerViaSection(
            drill_mm=float(v.drill_mm),
            plating_mm=max(plating_mm, 0.005),
            pad_mm=float(v.pad_mm),
            barrel_s_m=float(assumed_barrel_s_m),
            layers=layer_cfgs,
            dielectric_gaps_mm=tuple(gaps_mm),
            start_layer_index=s_idx,
            end_layer_index=e_idx,
        )
        extra["pulse_3d"] = solve_multilayer_via_pulse_3d(
            sec,
            current_a=float(eff_current if eff_current is not None else 1.0),
            duration_ms=float(pulse_duration_ms),
            ambient_temp_c=float(ambient_temp_c),
            refinement=1,
            n_steps=20,
            h_conv_w_per_m2k=float(h_conv_w_per_m2k),
            thermal_outer_radius_mm=float(thermal_outer_radius_mm),
        )
    return _seal_power_payload(
        {
            "ok": True,
            "board_name": getattr(board, "name", ""),
            "mode": "via_3d",
            **res,
            **extra,
        },
        surface=surface,
    )


def run_power_via_3d(
    board_path: Path,
    *,
    via_index: int | None = None,
    net: str | None = None,
    assumed_plating_um: float | None = None,
    assumed_barrel_s_m: float = 5.8e7,
    assume_nominal_copper: bool = False,
    current_a: float | None = None,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None = None,
    levels: Sequence[int] = (1, 2, 4),
    assumed_contact_rho_ohm_m2: float | Sequence[float] | Mapping[int, float] = 0.0,
    unconnected_inner_pads: str = "antipad",
    assumed_fill_sigma_s_per_m: float | None = None,
    assumed_fill_k_w_per_mk: float | None = None,
    coupled_thermal: bool = False,
    thermal_model: str = "network",
    pulse_duration_ms: float | None = None,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 10.0,
    fields: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run multilayer 3D via conduction (+ optional self-heating/pulse) FEM on a PCB file."""
    board = load_board(board_path)
    out = run_power_via_3d_on_board(
        board,
        via_index=via_index,
        net=net,
        assumed_plating_um=assumed_plating_um,
        assumed_barrel_s_m=assumed_barrel_s_m,
        assume_nominal_copper=assume_nominal_copper,
        current_a=current_a,
        port_currents_a=port_currents_a,
        port_voltages_v=port_voltages_v,
        levels=levels,
        assumed_contact_rho_ohm_m2=assumed_contact_rho_ohm_m2,
        unconnected_inner_pads=unconnected_inner_pads,
        assumed_fill_sigma_s_per_m=assumed_fill_sigma_s_per_m,
        assumed_fill_k_w_per_mk=assumed_fill_k_w_per_mk,
        coupled_thermal=coupled_thermal,
        thermal_model=thermal_model,
        pulse_duration_ms=pulse_duration_ms,
        ambient_temp_c=ambient_temp_c,
        h_conv_w_per_m2k=h_conv_w_per_m2k,
        thermal_outer_radius_mm=thermal_outer_radius_mm,
        fields=fields,
        surface=surface,
    )
    _write_out_json(out, out_json, pretty=pretty)
    return out


def run_power_thermal_volume_on_board(
    board: Any,
    *,
    refdes: str | None = None,
    pins: Sequence[str] | None = None,
    bounds_mm: Sequence[float] | None = None,
    side_mm: float = 6.0,
    power_w: float = 0.5,
    pad_powers_w: Mapping[str, float] | None = None,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    bottom_isothermal: bool = False,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    lateral_bc: str = "robin_25d",
    global_dx_mm: float = 0.5,
    levels: Sequence[int] = (1, 2, 3),
    nx_base: int = 12,
    max_cells: int = 150_000,
    nominal_copper_385: bool = False,
    assume_nominal_materials: bool = False,
    include_vias: bool = True,
    fields: bool = False,
    transient: bool = False,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    time_scheme: str = "crank_nicolson",
    waveform: str = "step",
    heat_s: float | None = None,
    period_s: float | None = None,
    duty_cycle: float | None = None,
    optimize_epad_vias: bool = False,
    target_delta_t_k: float = 30.0,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run multilayer 3D steady/transient thermal FVM with thermal vias and 2.5D coupling."""
    from eprjphys.solvers.thermal_volume import (
        board_roi_thermal_3d,
        board_roi_thermal_3d_transient,
    )

    eff_bounds: tuple[float, float, float, float] | None = None
    if bounds_mm is not None:
        if len(bounds_mm) != 4:
            raise ValueError("bounds_mm must contain 4 numbers: [x0, y0, x1, y1].")
        eff_bounds = (
            float(bounds_mm[0]),
            float(bounds_mm[1]),
            float(bounds_mm[2]),
            float(bounds_mm[3]),
        )
    source_mm = None
    if refdes is None and eff_bounds is not None:
        x0, y0, x1, y1 = eff_bounds
        cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
        source_mm = (cx, cy, min(2.0, 0.4 * (x1 - x0)), min(2.0, 0.4 * (y1 - y0)))

    res = board_roi_thermal_3d(
        board,
        refdes=refdes,
        pins=tuple(pins) if pins is not None else None,
        bounds_mm=eff_bounds,
        side_mm=float(side_mm),
        power_w=float(power_w),
        pad_powers_w=pad_powers_w,
        source_mm=source_mm,
        ambient_c=float(ambient_c),
        top_h_w_m2k=float(top_h_w_m2k),
        bottom_h_w_m2k=float(bottom_h_w_m2k),
        bottom_isothermal=bool(bottom_isothermal),
        emissivity=float(emissivity),
        include_radiation=bool(include_radiation),
        lateral_bc=lateral_bc,  # type: ignore[arg-type]
        global_dx_mm=float(global_dx_mm),
        levels=tuple(int(n) for n in levels),
        nx_base=int(nx_base),
        max_cells=int(max_cells),
        nominal_copper_385=bool(nominal_copper_385),
        assume_nominal_materials=bool(assume_nominal_materials),
        include_vias=bool(include_vias),
        fields=bool(fields),
    )
    extra_tr: dict[str, Any] = {}
    if transient:
        extra_tr["transient"] = board_roi_thermal_3d_transient(
            board,
            refdes=refdes,
            pins=tuple(pins) if pins is not None else None,
            bounds_mm=eff_bounds,
            side_mm=float(side_mm),
            power_w=float(power_w),
            pad_powers_w=pad_powers_w,
            source_mm=source_mm,
            ambient_c=float(ambient_c),
            top_h_w_m2k=float(top_h_w_m2k),
            bottom_h_w_m2k=float(bottom_h_w_m2k),
            bottom_isothermal=bool(bottom_isothermal),
            emissivity=float(emissivity),
            include_radiation=bool(include_radiation),
            lateral_bc=lateral_bc,  # type: ignore[arg-type]
            global_dx_mm=float(global_dx_mm),
            refinement=1,
            nx_base=int(nx_base),
            max_cells=min(int(max_cells), 40_000),
            nominal_copper_385=bool(nominal_copper_385),
            assume_nominal_materials=bool(assume_nominal_materials),
            include_vias=bool(include_vias),
            duration_s=float(duration_s),
            dt_s=float(dt_s),
            time_scheme=time_scheme,  # type: ignore[arg-type]
            waveform=waveform,  # type: ignore[arg-type]
            heat_s=heat_s,
            period_s=period_s,
            duty_cycle=duty_cycle,
        )
    if optimize_epad_vias and refdes is not None:
        from eprjphys.solvers.thermal_via_optimizer import board_optimize_epad_vias

        extra_tr["epad_via_optimization"] = board_optimize_epad_vias(
            board,
            refdes,
            power_w=float(power_w),
            target_delta_t_k=float(target_delta_t_k),
            ambient_temp_c=float(ambient_c),
            h_conv_w_per_m2k=float(top_h_w_m2k),
        )
    return _seal_power_payload(
        {
            "ok": True,
            "board_name": getattr(board, "name", ""),
            "mode": "thermal_volume",
            **res,
            **extra_tr,
        },
        surface=surface,
    )


def run_power_thermal_volume(
    board_path: Path,
    *,
    refdes: str | None = None,
    pins: Sequence[str] | None = None,
    bounds_mm: Sequence[float] | None = None,
    side_mm: float = 6.0,
    power_w: float = 0.5,
    pad_powers_w: Mapping[str, float] | None = None,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    bottom_isothermal: bool = False,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    lateral_bc: str = "robin_25d",
    global_dx_mm: float = 0.5,
    levels: Sequence[int] = (1, 2, 3),
    nx_base: int = 12,
    max_cells: int = 150_000,
    nominal_copper_385: bool = False,
    assume_nominal_materials: bool = False,
    include_vias: bool = True,
    fields: bool = False,
    transient: bool = False,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    time_scheme: str = "crank_nicolson",
    waveform: str = "step",
    heat_s: float | None = None,
    period_s: float | None = None,
    duty_cycle: float | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run multilayer 3D steady/transient thermal FVM on a PCB file."""
    board = load_board(board_path)
    out = run_power_thermal_volume_on_board(
        board,
        refdes=refdes,
        pins=pins,
        bounds_mm=bounds_mm,
        side_mm=side_mm,
        power_w=power_w,
        pad_powers_w=pad_powers_w,
        ambient_c=ambient_c,
        top_h_w_m2k=top_h_w_m2k,
        bottom_h_w_m2k=bottom_h_w_m2k,
        bottom_isothermal=bottom_isothermal,
        emissivity=emissivity,
        include_radiation=include_radiation,
        lateral_bc=lateral_bc,
        global_dx_mm=global_dx_mm,
        levels=levels,
        nx_base=nx_base,
        max_cells=max_cells,
        nominal_copper_385=nominal_copper_385,
        assume_nominal_materials=assume_nominal_materials,
        include_vias=include_vias,
        fields=fields,
        transient=transient,
        duration_s=duration_s,
        dt_s=dt_s,
        time_scheme=time_scheme,
        waveform=waveform,
        heat_s=heat_s,
        period_s=period_s,
        duty_cycle=duty_cycle,
        surface=surface,
    )
    _write_out_json(out, out_json, pretty=pretty)
    return out


def _serialize_heat_sources(
    board: Any,
    interface: Any,
    *,
    pad_temps_c: Mapping[str, float] | None,
    package_temp_c: float | None,
    power_w: float | None,
) -> list[dict[str, Any]]:
    cu = sorted(board.copper_layers(), key=lambda s: s.index)
    layer_names = [s.name for s in cu]
    bbox = board.bounding_box_mm()
    x0, y0, x1, y1 = interface.region.bounds
    if bbox is not None:
        bx0, by0, bx1, by1 = bbox
        x0, y0 = min(x0, bx0), min(y0, by0)
        x1, y1 = max(x1, bx1), max(y1, by1)
    dx = 0.5
    nx = max(4, math.ceil((x1 - x0) / dx) + 2)
    ny = max(4, math.ceil((y1 - y0) / dx) + 2)
    x_coords = (x0 - 0.5 * dx) + (np.arange(nx) + 0.5) * dx
    y_coords = (y0 - 0.5 * dx) + (np.arange(ny) + 0.5) * dx
    specs = interface.to_per_pad_heat_sources(
        layer_names,
        x_coords,
        y_coords,
        dx,
        dx,
        pad_temps_c=pad_temps_c,
        package_temp_c=package_temp_c,
        power_w=power_w,
    )
    return [
        {
            "name": sp.name,
            "layer": sp.layer,
            "power_w": float(sp.power_w),
            "theta_jb_c_per_w": float(sp.theta_jb_c_per_w)
            if sp.theta_jb_c_per_w is not None
            else None,
            "body_area_mm2": float(sp.body_area_mm2) if sp.body_area_mm2 is not None else None,
            "contact_wkb_hex": sp.contact_wkb_hex,
            "contact_clipped_to_board": bool(sp.contact_clipped_to_board),
        }
        for sp in specs
    ]


def _parse_pre_extracted_faces(raw_faces: Sequence[Mapping[str, Any]]) -> Any:
    from eprjphys.adapters.step_faces import StepContactFaces, StepFoot

    if not raw_faces:
        raise ValueError("pre_extracted_faces must be non-empty.")
    feet: list[StepFoot] = []
    for idx, item in enumerate(raw_faces):
        if not isinstance(item, Mapping):
            raise ValueError(f"pre_extracted_faces[{idx}] must be an object.")
        sid = int(item.get("solid_id", idx + 1))
        z_mm = float(item.get("z_mm", 0.0))
        if "polygon_xy" in item and item["polygon_xy"] is not None:
            poly = shapely.Polygon(item["polygon_xy"])
        elif "box_mm" in item and item["box_mm"] is not None:
            bx0, by0, bx1, by1 = (float(v) for v in item["box_mm"])
            poly = shapely.box(bx0, by0, bx1, by1)
        else:
            raise ValueError(
                f"pre_extracted_faces[{idx}] requires 'polygon_xy' or 'box_mm'."
            )
        if not poly.is_valid or poly.is_empty or poly.area <= 0.0:
            raise ValueError(f"pre_extracted_faces[{idx}] has invalid polygon geometry.")
        feet.append(StepFoot(solid_id=sid, z_mm=z_mm, polygon=poly))

    lowest = min(f.z_mm for f in feet)
    max_sid = max(f.solid_id for f in feet)
    return StepContactFaces(
        sha256="pre_extracted_json",
        backend="pre_extracted_json",
        feet=tuple(feet),
        lowest_mm=float(lowest),
        solid_count=int(max_sid),
        deflection_mm=0.002,
        allow_curved_edges=True,
    )


def _solve_pre_extracted_contact(
    board: Any,
    faces: Any,
    *,
    refdes: str,
    pins: tuple[str, ...],
    placement: Any,
    bond: Any,
    specific_m2k_w: float,
    power_w: float,
    solid_pins: tuple[tuple[int, str], ...],
    allow_partial_pins: bool,
    pad_temps_c: Mapping[str, float] | None,
    package_temp_c: float | None,
) -> tuple[dict[str, Any], Any]:
    from eprjphys.adapters.step_faces import TOL_MM
    from eprjphys.services.step_contact import (
        PadContactPatch,
        StepContactInterface,
        _lands,
        _regions,
        _transform_poly,
    )
    from eprjphys.solvers.multiphysics_core import ConservationAudit, PhysicsProvenance

    comps = [c for c in board.components if c.refdes == refdes]
    comp_layer = comps[0].layer if len(comps) == 1 else None
    resolved_layer, lands = _lands(board, refdes, pins, layer_name=comp_layer)
    thickness = bond.thickness_um * 0.001
    specific = float(specific_m2k_w) + bond.effective_specific_m2k_w()
    by_solid: dict[int, set[str]] = {}
    for sid, pin in solid_pins:
        if pin not in pins:
            raise ValueError(f"Unknown pin {pin!r} in solid_pins.")
        by_solid.setdefault(int(sid), set()).add(pin)

    per_solid: dict[int, list[shapely.Geometry]] = {}
    for foot in faces.feet:
        if foot.solid_id in by_solid and abs(foot.z_mm + placement.z_mm - thickness) <= TOL_MM:
            per_solid.setdefault(foot.solid_id, []).append(_transform_poly(foot.polygon, placement))
    if not per_solid:
        raise ValueError("No selected pre-extracted downward face meets bond thickness.")
    by_solid_geom = {s: shapely.union_all(pp) for s, pp in per_solid.items()}

    patches: list[tuple[str, shapely.Polygon]] = []
    missed: list[str] = []
    for pin, land in zip(pins, lands, strict=True):
        intended = [geom for s, geom in by_solid_geom.items() if pin in by_solid[s]]
        if not intended:
            missed.append(pin)
            continue
        pieces = list(_regions(land.intersection(shapely.union_all(intended))))
        if not pieces:
            missed.append(pin)
        patches.extend((pin, p) for p in pieces)
    if missed and not allow_partial_pins:
        raise ValueError(f"Missing physical contact on assigned pads: {missed}")
    if not patches:
        raise ValueError("No positive contact area on selected pads.")

    geom = shapely.union_all([p for _, p in patches])
    total = float(geom.area)
    resistance = specific / (total * 1e-6)
    pad_patches: list[PadContactPatch] = []
    distribution: list[dict[str, Any]] = []
    for pin, p in patches:
        g = float(p.area) * 1e-6 / specific
        pad_patches.append(
            PadContactPatch(
                pin=pin,
                region=p,
                area_mm2=float(p.area),
                conductance_w_k=g,
                resistance_k_w=1.0 / g,
                specific_m2k_w=specific,
            )
        )
        distribution.append(
            {
                "pin": pin,
                "area_mm2": float(p.area),
                "conductance_w_k": g,
                "resistance_k_w": 1.0 / g,
                "isothermal_share_w": float(power_w) * resistance * g,
                "contact_wkb_hex": p.wkb_hex,
            }
        )
    interface = StepContactInterface(
        refdes,
        resolved_layer,
        geom,
        resistance,
        float(power_w),
        pad_patches=tuple(pad_patches),
        total_specific_m2k_w=specific,
    )
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Parallel_1D_Robin_Thermal_Contact_Interface",
        material_basis="user_override",
        validity_bounds=(
            "Pre-extracted JSON contact polygons (OCP B-Rep bypassed)",
            "Uniform bond thickness and void fraction",
        ),
        failure_conditions=("Requires full STEP B-Rep verification via cadquery-ocp-novtk",),
        confidence_level="screen_only",
        conservation=ConservationAudit(checked=True, passed=True, energy_rel_error=0.0),
    )
    report = {
        "source": "pre_extracted_faces",
        "layer": resolved_layer,
        "refdes": refdes,
        "selected_pins": list(pins),
        "missed_pins": missed,
        "effective_area_mm2": total,
        "resistance_k_w": resistance,
        "power_w": float(power_w),
        "isothermal_drop_k": float(power_w) * resistance,
        "patches": distribution,
        "provenance": prov.to_dict(),
    }
    return report, interface


def _parse_solid_id(raw_id: Any) -> int:
    if isinstance(raw_id, bool):
        raise ValueError(f"Invalid solid_id in solid_pins: {raw_id!r}")
    if isinstance(raw_id, int):
        return raw_id
    if isinstance(raw_id, str):
        text = raw_id.strip()
        if not text:
            raise ValueError("Invalid empty solid_id in solid_pins.")
        try:
            return int(text, 10)
        except ValueError as exc:
            raise ValueError(f"Invalid solid_id in solid_pins: {raw_id!r}") from exc
    raise ValueError(f"Invalid solid_id in solid_pins: {raw_id!r}")


def _parse_solid_pin_name(raw_pin: Any) -> str:
    if raw_pin is None or isinstance(raw_pin, (bool, Mapping, list, tuple, set)):
        raise ValueError(f"Invalid pin in solid_pins: {raw_pin!r}")
    pin = str(raw_pin).strip()
    if not pin:
        raise ValueError("Pin name in solid_pins must be non-empty.")
    return pin


def _parse_solid_pins(solid_pins: Any) -> tuple[tuple[int, str], ...] | None:
    if solid_pins is None:
        return None
    if isinstance(solid_pins, (str, bytes, bytearray)):
        raise ValueError(
            "solid_pins must be a {solid_id: pin} mapping or a list of "
            "[solid_id, pin] / {'solid_id', 'pin'} entries."
        )
    pairs: list[tuple[int, str]] = []
    if isinstance(solid_pins, Mapping):
        if not solid_pins:
            raise ValueError("solid_pins must contain at least one solid-to-pin mapping.")
        for raw_id, raw_pin in solid_pins.items():
            pairs.append((_parse_solid_id(raw_id), _parse_solid_pin_name(raw_pin)))
        return tuple(pairs)
    if isinstance(solid_pins, Sequence):
        if not solid_pins:
            raise ValueError("solid_pins must contain at least one solid-to-pin mapping.")
        for item in solid_pins:
            if isinstance(item, Mapping):
                if "solid_id" not in item or "pin" not in item:
                    raise ValueError("Each solid_pins object must include 'solid_id' and 'pin'.")
                pairs.append(
                    (_parse_solid_id(item["solid_id"]), _parse_solid_pin_name(item["pin"]))
                )
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes, bytearray)):
                if len(item) != 2:
                    raise ValueError(
                        "Each solid_pins pair must have length 2: [solid_id, pin]."
                    )
                pairs.append((_parse_solid_id(item[0]), _parse_solid_pin_name(item[1])))
            else:
                raise ValueError(
                    "Each solid_pins entry must be [solid_id, pin] or {'solid_id', 'pin'}."
                )
        return tuple(pairs)
    raise ValueError(
        "solid_pins must be a {solid_id: pin} mapping or a list of "
        "[solid_id, pin] / {'solid_id', 'pin'} entries."
    )


def run_power_step_contact_on_board(
    board: Any,
    *,
    refdes: str,
    step_path: Path | str | None = None,
    step_base64: str | None = None,
    pre_extracted_faces: Sequence[Mapping[str, Any]] | None = None,
    pins: Sequence[str] | None = None,
    yaw_deg: float | None = None,
    x_mm: float | None = None,
    y_mm: float | None = None,
    z_mm: float | None = None,
    mirror_y: bool | None = None,
    bond_material: str = "solder",
    bond_thickness_um: float = 50.0,
    bond_k_w_mk: float = 50.0,
    void_fraction: float = 0.0,
    specific_m2k_w: float = 0.0,
    power_w: float = 1.0,
    solid_pins: (
        Mapping[str | int, str]
        | Sequence[Sequence[Any]]
        | Sequence[Mapping[str, Any]]
        | None
    ) = None,
    allow_partial_pins: bool = False,
    allow_curved_edges: bool = True,
    deflection_mm: float = 0.002,
    pad_temps_c: Mapping[str, float] | None = None,
    package_temp_c: float | None = None,
    run_3d_thermal: bool = False,
    transient_3d: bool = False,
    compact_rc: bool = False,
    n_stages: int = 4,
    subckt_name: str = "STEP_PKG_THERMAL",
    assume_nominal_materials: bool = False,
    package_capacitance_j_per_k: float = 0.05,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    lateral_bc: str = "robin_25d",
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run STEP B-Rep contact alignment, thermal conductance, and HeatSourceSpec export."""
    from eprjphys.adapters.step_faces import read_step_contact_faces
    from eprjphys.services.step_contact import (
        Bond,
        ContactSelection,
        Placement,
        step_contact,
        suggest_step_alignment_and_selection,
    )
    from eprjphys.solvers.multiphysics_core import PhysicsProvenance

    bond = Bond(
        material=bond_material,
        thickness_um=float(bond_thickness_um),
        k_w_mk=float(bond_k_w_mk),
        void_fraction=float(void_fraction),
    )
    bond_mm = bond.thickness_um * 0.001

    parsed_solid_pins = _parse_solid_pins(solid_pins)

    pins_tuple = tuple(str(p) for p in pins) if pins is not None else None

    if pre_extracted_faces is not None:
        faces = _parse_pre_extracted_faces(pre_extracted_faces)
        suggestion = suggest_step_alignment_and_selection(
            board,
            refdes,
            faces,
            pins=pins_tuple,
            bond_thickness_mm=bond_mm,
        )
        if parsed_solid_pins is None:
            prov = PhysicsProvenance(
                model_basis="analytical",
                governing_equation="STEP_Auto_Alignment_Projection",
                material_basis="user_override",
                validity_bounds=("Pre-extracted JSON faces projected onto PCB component pads",),
                failure_conditions=("Requires explicit confirmation of solid_pins before solve",),
                confidence_level="screen_only",
            ).to_dict()
            return _seal_power_payload(
                {
                    "ok": True,
                    "board_name": getattr(board, "name", ""),
                    "mode": "alignment_suggestion",
                    "source": "pre_extracted_faces",
                    "step_sha256": faces.sha256,
                    "ocp": faces.backend,
                    "face_count": len(faces.feet),
                    "solid_count": faces.solid_count,
                    "suggestion": suggestion.to_dict(),
                    "requires_confirmation": True,
                    "provenance": prov,
                },
                surface=surface,
            )

        placement = Placement(
            yaw_deg=float(yaw_deg if yaw_deg is not None else suggestion.placement.yaw_deg),
            x_mm=float(x_mm if x_mm is not None else suggestion.placement.x_mm),
            y_mm=float(y_mm if y_mm is not None else suggestion.placement.y_mm),
            z_mm=float(z_mm if z_mm is not None else suggestion.placement.z_mm),
            mirror_y=bool(
                mirror_y if mirror_y is not None else suggestion.placement.mirror_y
            ),
        )
        eff_pins = pins_tuple or tuple(dict.fromkeys(pin for _, pin in parsed_solid_pins))
        report, interface = _solve_pre_extracted_contact(
            board,
            faces,
            refdes=refdes,
            pins=eff_pins,
            placement=placement,
            bond=bond,
            specific_m2k_w=float(specific_m2k_w),
            power_w=float(power_w),
            solid_pins=parsed_solid_pins,
            allow_partial_pins=bool(allow_partial_pins),
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
        )
        cond_report = interface.effective_interface_conductances(
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
            power_w=float(power_w),
        )
        heat_sources = _serialize_heat_sources(
            board,
            interface,
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
            power_w=float(power_w),
        )
        compact_rc_res: dict[str, Any] | None = None
        if compact_rc:
            from eprjphys.services.step_contact import extract_step_contact_compact_rc

            compact_rc_res = extract_step_contact_compact_rc(
                board,
                interface,
                power_step_w=float(power_w),
                package_capacitance_j_per_k=float(package_capacitance_j_per_k),
                side_mm=float(side_mm),
                ambient_c=float(ambient_c),
                lateral_bc=lateral_bc,
                assume_nominal_materials=bool(assume_nominal_materials),
                duration_s=float(duration_s),
                dt_s=float(dt_s),
                n_stages=int(n_stages),
                subckt_name=str(subckt_name),
            )
        return _seal_power_payload(
            {
                "ok": True,
                "board_name": getattr(board, "name", ""),
                "mode": "step_compact_rc" if compact_rc else "step_contact",
                "report": report,
                "non_isothermal_conductance": cond_report,
                "heat_sources": heat_sources,
                "compact_rc": compact_rc_res,
                "provenance": (
                    compact_rc_res["provenance"]
                    if compact_rc_res is not None
                    else cond_report["provenance"]
                ),
            },
            surface=surface,
        )

    if step_path is None and not (isinstance(step_base64, str) and step_base64.strip()):
        raise ValueError("Provide step_path, step_base64, or pre_extracted_faces.")

    with tempfile.TemporaryDirectory() as tmp_dir:
        if step_path is not None:
            eff_step_path = Path(step_path)
            if not eff_step_path.is_file():
                raise FileNotFoundError(f"STEP file not found: {eff_step_path}")
        else:
            raw_b64 = str(step_base64 or "").strip()
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                step_bytes = base64.b64decode("".join(raw_b64.split()), validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("Invalid base64 encoding for step_base64.") from exc
            eff_step_path = Path(tmp_dir) / "package.step"
            eff_step_path.write_bytes(step_bytes)

        try:
            faces = read_step_contact_faces(
                eff_step_path,
                allow_curved_edges=bool(allow_curved_edges),
                deflection_mm=float(deflection_mm),
            )
        except RuntimeError as exc:
            low = str(exc).lower()
            if "ocp" in low or "cadquery-ocp" in low:
                raise OcpNotInstalledError(str(exc)) from exc
            raise

        suggestion = suggest_step_alignment_and_selection(
            board,
            refdes,
            faces,
            pins=pins_tuple,
            bond_thickness_mm=bond_mm,
        )
        if parsed_solid_pins is None:
            prov = PhysicsProvenance(
                model_basis="analytical",
                governing_equation="STEP_Auto_Alignment_Projection",
                material_basis="user_override",
                validity_bounds=(
                    "Downward planar/curved STEP B-Rep faces projected onto PCB component pads",
                ),
                failure_conditions=("Requires explicit confirmation of solid_pins before solve",),
                confidence_level="screen_only",
            ).to_dict()
            return _seal_power_payload(
                {
                    "ok": True,
                    "board_name": getattr(board, "name", ""),
                    "mode": "alignment_suggestion",
                    "source": "step_brep",
                    "step_sha256": faces.sha256,
                    "ocp": faces.backend,
                    "face_count": len(faces.feet),
                    "solid_count": faces.solid_count,
                    "suggestion": suggestion.to_dict(),
                    "requires_confirmation": True,
                    "provenance": prov,
                },
                surface=surface,
            )

        placement = Placement(
            yaw_deg=float(yaw_deg if yaw_deg is not None else suggestion.placement.yaw_deg),
            x_mm=float(x_mm if x_mm is not None else suggestion.placement.x_mm),
            y_mm=float(y_mm if y_mm is not None else suggestion.placement.y_mm),
            z_mm=float(z_mm if z_mm is not None else suggestion.placement.z_mm),
            mirror_y=bool(
                mirror_y if mirror_y is not None else suggestion.placement.mirror_y
            ),
        )
        eff_pins = pins_tuple or tuple(dict.fromkeys(pin for _, pin in parsed_solid_pins))
        selection = ContactSelection(
            step_sha256=faces.sha256,
            ocp=faces.backend,
            solid_pins=parsed_solid_pins,
        )
        report, interface = step_contact(
            board,
            eff_step_path,
            refdes=refdes,
            pins=eff_pins,
            placement=placement,
            bonds=(bond,),
            specific_m2k_w=float(specific_m2k_w),
            power_w=float(power_w),
            selection=selection,
            allow_partial_pins=bool(allow_partial_pins),
            layer=suggestion.layer,
            allow_curved_edges=bool(allow_curved_edges),
            deflection_mm=float(deflection_mm),
        )
        cond_report = interface.effective_interface_conductances(
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
            power_w=float(power_w),
        )
        heat_sources = _serialize_heat_sources(
            board,
            interface,
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
            power_w=float(power_w),
        )
        coupled_3d: dict[str, Any] | None = None
        coupled_3d_transient: dict[str, Any] | None = None
        compact_rc_res: dict[str, Any] | None = None
        if compact_rc:
            from eprjphys.services.step_contact import extract_step_contact_compact_rc

            compact_rc_res = extract_step_contact_compact_rc(
                board,
                interface,
                power_step_w=float(power_w),
                package_capacitance_j_per_k=float(package_capacitance_j_per_k),
                side_mm=float(side_mm),
                ambient_c=float(ambient_c),
                lateral_bc=lateral_bc,
                assume_nominal_materials=bool(assume_nominal_materials),
                duration_s=float(duration_s),
                dt_s=float(dt_s),
                n_stages=int(n_stages),
                subckt_name=str(subckt_name),
            )
        if run_3d_thermal:
            from eprjphys.services.step_contact import solve_step_contact_3d_thermal

            coupled_3d = solve_step_contact_3d_thermal(
                board,
                interface,
                power_w=float(power_w),
                side_mm=float(side_mm),
                ambient_c=float(ambient_c),
                lateral_bc=lateral_bc,
                assume_nominal_materials=bool(assume_nominal_materials),
            )
            if transient_3d:
                from eprjphys.services.step_contact import solve_step_contact_3d_transient

                coupled_3d_transient = solve_step_contact_3d_transient(
                    board,
                    interface,
                    power_w=float(power_w),
                    package_capacitance_j_per_k=float(package_capacitance_j_per_k),
                    side_mm=float(side_mm),
                    ambient_c=float(ambient_c),
                    lateral_bc=lateral_bc,
                    assume_nominal_materials=bool(assume_nominal_materials),
                    duration_s=float(duration_s),
                    dt_s=float(dt_s),
                )
        return _seal_power_payload(
            {
                "ok": True,
                "board_name": getattr(board, "name", ""),
                "mode": "step_compact_rc" if compact_rc else "step_contact",
                "suggestion": suggestion.to_dict(),
                "report": report,
                "non_isothermal_conductance": cond_report,
                "heat_sources": heat_sources,
                "coupled_3d_thermal": coupled_3d,
                "thermal_3d_transient": coupled_3d_transient,
                "compact_rc": compact_rc_res,
                "provenance": (
                    compact_rc_res["provenance"]
                    if compact_rc_res is not None
                    else report.get("provenance", cond_report["provenance"])
                ),
            },
            surface=surface,
        )


def run_power_step_contact(
    board_path: Path,
    *,
    refdes: str,
    step_path: Path | str | None = None,
    step_base64: str | None = None,
    pre_extracted_faces: Sequence[Mapping[str, Any]] | None = None,
    pins: Sequence[str] | None = None,
    yaw_deg: float | None = None,
    x_mm: float | None = None,
    y_mm: float | None = None,
    z_mm: float | None = None,
    mirror_y: bool | None = None,
    bond_material: str = "solder",
    bond_thickness_um: float = 50.0,
    bond_k_w_mk: float = 50.0,
    void_fraction: float = 0.0,
    specific_m2k_w: float = 0.0,
    power_w: float = 1.0,
    solid_pins: (
        Mapping[str | int, str]
        | Sequence[Sequence[Any]]
        | Sequence[Mapping[str, Any]]
        | None
    ) = None,
    allow_partial_pins: bool = False,
    allow_curved_edges: bool = True,
    deflection_mm: float = 0.002,
    pad_temps_c: Mapping[str, float] | None = None,
    package_temp_c: float | None = None,
    run_3d_thermal: bool = False,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    lateral_bc: str = "robin_25d",
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run STEP B-Rep contact analysis from disk."""
    board = load_board(board_path)
    out = run_power_step_contact_on_board(
        board,
        refdes=refdes,
        step_path=step_path,
        step_base64=step_base64,
        pre_extracted_faces=pre_extracted_faces,
        pins=pins,
        yaw_deg=yaw_deg,
        x_mm=x_mm,
        y_mm=y_mm,
        z_mm=z_mm,
        mirror_y=mirror_y,
        bond_material=bond_material,
        bond_thickness_um=bond_thickness_um,
        bond_k_w_mk=bond_k_w_mk,
        void_fraction=void_fraction,
        specific_m2k_w=specific_m2k_w,
        power_w=power_w,
        solid_pins=solid_pins,
        allow_partial_pins=allow_partial_pins,
        allow_curved_edges=allow_curved_edges,
        deflection_mm=deflection_mm,
        pad_temps_c=pad_temps_c,
        package_temp_c=package_temp_c,
        run_3d_thermal=run_3d_thermal,
        side_mm=side_mm,
        ambient_c=ambient_c,
        lateral_bc=lateral_bc,
        surface=surface,
    )
    _write_out_json(out, out_json, pretty=pretty)
    return out


def run_power_thermal_stress_on_board(
    board: Any,
    *,
    delta_t_k: float = 75.0,
    ref_temp_c: float = 25.0,
    tg_c: float = 140.0,
    cte_pkg_ppm_per_k: float = 6.5,
    standoff_mm: float = 0.35,
    target_cycles: int = 1000,
    bow_limit_pct: float = 0.75,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level CLPT warpage, via Z-CTE, and solder-joint fatigue screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_stress_cte import board_thermal_mechanical_screening

    res = board_thermal_mechanical_screening(
        board,
        delta_t_k=delta_t_k,
        ref_temp_c=ref_temp_c,
        tg_c=tg_c,
        cte_pkg_ppm_per_k=cte_pkg_ppm_per_k,
        standoff_mm=standoff_mm,
        target_cycles=target_cycles,
        bow_limit_pct=bow_limit_pct,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_copper_neck_on_board(
    board: Any,
    *,
    net: str | None = None,
    layer: str | None = None,
    current_a: float = 2.0,
    max_temp_c: float = 105.0,
    ambient_c: float = 25.0,
    neck_width_mm: float | None = None,
    wide_width_mm: float | None = None,
    neck_length_mm: float = 2.0,
    pulse_duration_s: float | None = None,
    pulse_current_a: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level copper neck bottleneck detection and electro-thermal repair study."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.copper_neck_electrothermal import board_copper_neck_study

    res = board_copper_neck_study(
        board,
        net=net,
        layer=layer,
        current_a=current_a,
        max_temp_c=max_temp_c,
        ambient_c=ambient_c,
        neck_width_mm=neck_width_mm,
        wide_width_mm=wide_width_mm,
        neck_length_mm=neck_length_mm,
        pulse_duration_s=pulse_duration_s,
        pulse_current_a=pulse_current_a,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pdn_cavity_on_board(
    board: Any,
    *,
    f_min_hz: float = 1.0e7,
    f_max_hz: float = 3.0e9,
    n_points: int = 120,
    max_mode_m: int = 8,
    max_mode_n: int = 8,
    tan_delta: float = 0.018,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level rectangular power/ground cavity EM resonance screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pdn_cavity import board_pdn_cavity_screening

    res = board_pdn_cavity_screening(
        board,
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
        max_mode_m=max_mode_m,
        max_mode_n=max_mode_n,
        tan_delta=tan_delta,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_compact_rc(
    *,
    times_s: Sequence[float],
    z_th_k_w: Sequence[float],
    n_stages: int = 5,
    subckt_name: str = "EPRJPHYS_THERMAL",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Fit Foster RC compact thermal model and synthesize exact Cauer ladder + SPICE."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_compact_rc import extract_thermal_compact_model_from_step

    res = extract_thermal_compact_model_from_step(
        times_s,
        z_th_k_w,
        n_stages=n_stages,
        subckt_name=subckt_name,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_hv_creepage_on_board(
    board: Any,
    *,
    net_voltages_v: Mapping[str, float],
    standard: str = "iec60664",
    conductor_class: str = "external_coated",
    pollution_degree: int = 2,
    material_group: str = "IIIa",
    insulation: str = "basic",
    altitude_m: float = 2000.0,
    min_slot_width_mm: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level IPC-2221B / IEC 60664-1 clearance and slot-aware creepage audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.hv_creepage_clearance import board_hv_spacing_audit

    res = board_hv_spacing_audit(
        board,
        net_voltages_v,
        standard=standard,  # type: ignore[arg-type]
        conductor_class=conductor_class,  # type: ignore[arg-type]
        pollution_degree=pollution_degree,  # type: ignore[arg-type]
        material_group=material_group,  # type: ignore[arg-type]
        insulation=insulation,  # type: ignore[arg-type]
        altitude_m=altitude_m,
        min_slot_width_mm=min_slot_width_mm,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_peec_loop_on_board(
    board: Any,
    *,
    power_net: str,
    return_net: str = "GND",
    max_segments: int = 36,
    di_dt_a_per_ns: float | None = None,
    c_oss_pf: float | None = None,
    v_bus_v: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level 3D PEEC partial hot-loop inductance screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.peec_loop_inductance import board_hot_loop_inductance

    res = board_hot_loop_inductance(
        board,
        power_net=power_net,
        return_net=return_net,
        max_segments=max_segments,
        di_dt_a_per_ns=di_dt_a_per_ns,
        c_oss_pf=c_oss_pf,
        v_bus_v=v_bus_v,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_mlcc_derating_on_board(
    board: Any,
    *,
    rail_voltages_v: Mapping[str, float],
    temp_c: float = 65.0,
    default_dielectric: str = "X7R",
    default_rated_v: float = 16.0,
    max_voltage_ratio: float = 0.8,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level MLCC DC-bias and temperature derating audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.mlcc_derating import board_mlcc_derating_audit

    res = board_mlcc_derating_audit(
        board,
        rail_voltages_v,
        temp_c=temp_c,
        default_dielectric=default_dielectric,  # type: ignore[arg-type]
        default_rated_v=default_rated_v,
        max_voltage_ratio=max_voltage_ratio,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_copper_fusing_on_board(
    board: Any,
    *,
    net_fault_currents_a: Mapping[str, float],
    fault_duration_s: float = 0.01,
    ambient_c: float = 25.0,
    max_temp_c: float = 105.0,
    safety_factor: float = 1.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level Onderdonk adiabatic fusing and I^2*t audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.copper_fusing import board_fusing_and_ampacity_audit

    res = board_fusing_and_ampacity_audit(
        board,
        net_fault_currents_a,
        fault_duration_s=fault_duration_s,
        ambient_c=ambient_c,
        max_temp_c=max_temp_c,
        safety_factor=safety_factor,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_smps_stability(
    *,
    l_f_h: float,
    c_f_f: float,
    v_in_v: float,
    p_out_w: float,
    r_l_ohm: float = 0.02,
    r_c_ohm: float = 0.01,
    c_d_f: float = 0.0,
    r_d_ohm: float = 0.0,
    efficiency: float = 0.90,
    f_bw_hz: float = 50.0e3,
    target_margin_db: float = 6.0,
    auto_design_damper: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate Middlebrook SMPS input-filter stability and optional RC damper design."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.smps_stability import (
        SmpsConverterSpec,
        SmpsFilterSpec,
        design_optimal_rc_damper,
        evaluate_smps_input_stability,
    )

    filt = SmpsFilterSpec(
        l_f_h=l_f_h, c_f_f=c_f_f, r_l_ohm=r_l_ohm, r_c_ohm=r_c_ohm, c_d_f=c_d_f, r_d_ohm=r_d_ohm
    )
    conv = SmpsConverterSpec(
        v_in_v=v_in_v, p_out_w=p_out_w, efficiency=efficiency, f_bw_hz=f_bw_hz
    )
    res = evaluate_smps_input_stability(filt, conv, target_margin_db=target_margin_db)
    out: dict[str, Any] = {"ok": True, **res}
    if auto_design_damper:
        out["damper_design"] = design_optimal_rc_damper(
            filt, conv, target_margin_db=target_margin_db
        )
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_stencil_dfm_on_board(
    board: Any,
    *,
    stencil_thickness_mm: float = 0.12,
    ar_min: float = 0.66,
    asp_min: float = 1.50,
    epad_min_dim_mm: float = 2.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run IPC-7525 SMT stencil aperture and EPAD window-pane audit on a board."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.stencil_dfm import board_stencil_dfm_audit

    res = board_stencil_dfm_audit(
        board,
        stencil_thickness_mm=stencil_thickness_mm,
        ar_min=ar_min,
        asp_min=asp_min,
        epad_min_dim_mm=epad_min_dim_mm,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_switching_loss(
    *,
    v_in_v: float,
    v_out_v: float,
    i_out_a: float,
    f_sw_hz: float,
    inductance_h: float,
    rds_on_25c_ohm: float = 0.015,
    qg_c: float = 15.0e-9,
    c_oss_f: float = 200.0e-12,
    t_rise_s: float = 10.0e-9,
    t_fall_s: float = 10.0e-9,
    r_th_ja_k_w: float = 40.0,
    dcr_25c_ohm: float = 0.015,
    ambient_c: float = 25.0,
    sweep_f_sw: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate synchronous buck electro-thermal switching losses and frequency sweep."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.switching_loss import (
        MosfetSpec,
        SyncBuckSpec,
        evaluate_sync_buck_losses,
        sweep_switching_frequency,
    )

    stage = SyncBuckSpec(
        v_in_v=v_in_v,
        v_out_v=v_out_v,
        i_out_a=i_out_a,
        f_sw_hz=f_sw_hz,
        inductance_h=inductance_h,
        dcr_25c_ohm=dcr_25c_ohm,
        ambient_c=ambient_c,
    )
    fet = MosfetSpec(
        name="Q_SW",
        rds_on_25c_ohm=rds_on_25c_ohm,
        qg_c=qg_c,
        c_oss_f=c_oss_f,
        t_rise_s=t_rise_s,
        t_fall_s=t_fall_s,
        r_th_ja_k_w=r_th_ja_k_w,
    )
    res = evaluate_sync_buck_losses(stage, fet)
    out: dict[str, Any] = {"ok": True, **res}
    if sweep_f_sw:
        out["frequency_sweep"] = sweep_switching_frequency(stage, fet)
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_ac_harmonic_loss(
    *,
    waveform: str = "triangular",
    width_mm: float = 2.0,
    thickness_um: float = 70.0,
    gap_um: float = 200.0,
    i_dc_a: float = 0.0,
    i_peak_a: float = 1.0,
    f_sw_hz: float = 500.0e3,
    duty_cycle: float = 0.5,
    rise_frac: float = 0.02,
    n_harmonics: int = 15,
    temp_c: float = 25.0,
    foil_mode: str = "analytical_1d",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate multi-harmonic nonsinusoidal AC copper loss (1D or 2D MQS FEM)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ac_harmonic_loss import evaluate_harmonic_ac_copper_loss

    res = evaluate_harmonic_ac_copper_loss(
        waveform,  # type: ignore[arg-type]
        width_mm=width_mm,
        thickness_um=thickness_um,
        gap_um=gap_um,
        i_dc_a=i_dc_a,
        i_peak_a=i_peak_a,
        f_sw_hz=f_sw_hz,
        duty_cycle=duty_cycle,
        rise_frac=rise_frac,
        n_harmonics=n_harmonics,
        temp_c=temp_c,
        foil_mode=foil_mode,  # type: ignore[arg-type]
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_panel_thermal(
    *,
    nx: int = 3,
    ny: int = 3,
    board_width_mm: float = 40.0,
    board_height_mm: float = 40.0,
    board_power_w: float = 2.5,
    ambient_c: float = 25.0,
    h_conv_w_m2k: float = 12.0,
    emissivity: float = 0.85,
    tab_conductance_w_k: float = 0.08,
    edge_cooling_factor: float = 1.15,
    max_board_temp_c: float = 85.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve coupled multi-board panelized thermal array equilibrium."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.panel_thermal_array import PanelThermalSpec, solve_panel_thermal_array

    spec = PanelThermalSpec(
        nx=nx,
        ny=ny,
        board_width_mm=board_width_mm,
        board_height_mm=board_height_mm,
        board_power_w=board_power_w,
        ambient_c=ambient_c,
        h_conv_w_m2k=h_conv_w_m2k,
        emissivity=emissivity,
        tab_conductance_w_k=tab_conductance_w_k,
        edge_cooling_factor=edge_cooling_factor,
        max_board_temp_c=max_board_temp_c,
    )
    res = solve_panel_thermal_array(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_board_thermal_rc_on_board(
    board: Any,
    *,
    refdes: str,
    power_w: float = 0.5,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    n_stages: int = 4,
    lateral_bc: str = "robin_25d",
    assume_nominal_materials: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run real-board 3D ROI transient FVM step solve and extract Foster/Cauer compact RC."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_compact_rc import board_extract_thermal_compact_rc

    res = board_extract_thermal_compact_rc(
        board,
        refdes=refdes,
        power_w=power_w,
        side_mm=side_mm,
        ambient_c=ambient_c,
        duration_s=duration_s,
        dt_s=dt_s,
        n_stages=n_stages,
        lateral_bc=lateral_bc,  # type: ignore[arg-type]
        assume_nominal_materials=assume_nominal_materials,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_tim_stack(
    *,
    layers: Sequence[Mapping[str, Any]],
    power_w: float,
    ambient_c: float = 25.0,
    heatsink_area_mm2: float = 2500.0,
    heatsink_base_mm: float = 3.0,
    heatsink_k_w_mk: float = 200.0,
    h_sink_w_m2k: float = 40.0,
    tj_max_c: float = 125.0,
    include_airflow_sweep: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate multi-layer TIM thermal stack, Lee spreading resistance, and airflow sweep."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_interface_stack import (
        ThermalLayer,
        evaluate_thermal_interface_stack,
        sweep_airflow_velocity,
    )

    layer_objs = [
        ThermalLayer(
            name=str(row["name"]),
            thickness_mm=float(row["thickness_mm"]),
            k_w_mk=float(row["k_w_mk"]),
            area_mm2=float(row["area_mm2"]),
            void_fraction=float(row.get("void_fraction", 0.0)),
            contact_r_m2k_w=float(row.get("contact_r_m2k_w", 0.0)),
        )
        for row in layers
    ]
    res = evaluate_thermal_interface_stack(
        layer_objs,
        power_w=power_w,
        ambient_c=ambient_c,
        heatsink_area_mm2=heatsink_area_mm2,
        heatsink_base_mm=heatsink_base_mm,
        heatsink_k_w_mk=heatsink_k_w_mk,
        h_sink_w_m2k=h_sink_w_m2k,
        tj_max_c=tj_max_c,
    )
    out: dict[str, Any] = {"ok": True, **res}
    if include_airflow_sweep:
        out["airflow_sweep"] = sweep_airflow_velocity(
            layer_objs,
            power_w=power_w,
            heatsink_area_mm2=heatsink_area_mm2,
            ambient_c=ambient_c,
            tj_max_c=tj_max_c,
        )
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_bga_escape(
    *,
    rows: int = 16,
    cols: int = 16,
    pitch_mm: float = 0.80,
    pad_mm: float = 0.40,
    trace_width_mm: float = 0.10,
    clearance_mm: float = 0.10,
    dogbone_via_pad_mm: float = 0.45,
    dogbone_via_drill_mm: float = 0.20,
    pwr_gnd_ratio: float = 0.25,
    depop_rows: int = 0,
    depop_cols: int = 0,
    hdi_microvia_pad_mm: float = 0.25,
    hdi_microvia_drill_mm: float = 0.10,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Estimate BGA escape channel capacity and minimum signal layers (dog-bone vs HDI)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.bga_fanout_escape import BgaEscapeSpec, evaluate_bga_escape

    spec = BgaEscapeSpec(
        rows=rows,
        cols=cols,
        pitch_mm=pitch_mm,
        pad_mm=pad_mm,
        trace_width_mm=trace_width_mm,
        clearance_mm=clearance_mm,
        dogbone_via_pad_mm=dogbone_via_pad_mm,
        dogbone_via_drill_mm=dogbone_via_drill_mm,
        pwr_gnd_ratio=pwr_gnd_ratio,
        depop_rows=depop_rows,
        depop_cols=depop_cols,
        hdi_microvia_pad_mm=hdi_microvia_pad_mm,
        hdi_microvia_drill_mm=hdi_microvia_drill_mm,
    )
    out: dict[str, Any] = {"ok": True, **evaluate_bga_escape(spec)}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pdn_droop(
    *,
    v_nom_v: float = 1.2,
    droop_limit_pct: float = 5.0,
    c_bulk_f: float = 220.0e-6,
    c_cer_f: float = 47.0e-6,
    esl_cer_h: float = 0.15e-9,
    i_base_a: float = 0.5,
    i_step_a: float = 6.0,
    t_rise_s: float = 10.0e-9,
    duration_s: float = 12.0e-6,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate stiff 3-tier PDN load-step droop and VRM recovery transient."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.power_integrity_droop import PdnDroopSpec, simulate_pdn_load_step

    spec = PdnDroopSpec(
        v_nom_v=v_nom_v,
        droop_limit_pct=droop_limit_pct,
        c_bulk_f=c_bulk_f,
        c_cer_f=c_cer_f,
        esl_cer_h=esl_cer_h,
        i_base_a=i_base_a,
        i_step_a=i_step_a,
        t_rise_s=t_rise_s,
    )
    out: dict[str, Any] = {"ok": True, **simulate_pdn_load_step(spec, duration_s=duration_s)}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_reliability(
    *,
    tj_use_c: float = 85.0,
    tj_rated_c: float = 125.0,
    ic_base_life_hours: float = 50_000.0,
    cap_temp_c: float = 65.0,
    cap_rated_c: float = 105.0,
    cap_base_hours: float = 5_000.0,
    trace_j_use_a_mm2: float = 150.0,
    trace_j_ref_a_mm2: float = 300.0,
    trace_temp_c: float = 75.0,
    target_life_hours: float = 40_000.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate multi-mechanism electronics reliability lifetime budget."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_derating_reliability import evaluate_reliability_budget

    res = evaluate_reliability_budget(
        tj_use_c=tj_use_c,
        tj_rated_c=tj_rated_c,
        ic_base_life_hours=ic_base_life_hours,
        cap_temp_c=cap_temp_c,
        cap_rated_c=cap_rated_c,
        cap_base_hours=cap_base_hours,
        trace_j_use_a_mm2=trace_j_use_a_mm2,
        trace_j_ref_a_mm2=trace_j_ref_a_mm2,
        trace_temp_c=trace_temp_c,
        target_life_hours=target_life_hours,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_via_reliability(
    *,
    drill_mm: float = 0.30,
    plating_mm: float = 0.025,
    pad_mm: float = 0.60,
    layer_thicknesses_mm: Sequence[float] = (0.035, 0.035),
    dielectric_gaps_mm: Sequence[float] = (1.50,),
    current_a: float = 2.0,
    refinement: int = 1,
    thermal_model: str = "network",
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 15.0,
    thermal_outer_radius_mm: float = 8.0,
    tg_c: float = 150.0,
    cte_z_below_tg_ppm_per_k: float = 65.0,
    cte_z_above_tg_ppm_per_k: float = 250.0,
    target_cycles: int = 1000,
    t_low_c: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run 3D electro-thermal via FEM coupled with Z-CTE Coffin-Manson fatigue screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.analytical import copper_resistivity
    from eprjphys.solvers.via_fem_3d import (
        MultilayerViaSection,
        ViaLayerConfig,
        evaluate_via_3d_thermomechanical_reliability,
    )

    th_list = [float(t) for t in layer_thicknesses_mm]
    gap_list = [float(g) for g in dielectric_gaps_mm]
    if len(th_list) < 2 or len(gap_list) != len(th_list) - 1:
        raise ValueError("Require >= 2 layers and len(dielectric_gaps_mm) == len(layers) - 1")
    sigma_cu = 1.0 / copper_resistivity(ambient_temp_c)
    layers = tuple(
        ViaLayerConfig(
            name=f"L{i + 1}",
            thickness_mm=t,
            foil_s_m=sigma_cu,
            has_pad=True,
            full_plane=True,
        )
        for i, t in enumerate(th_list)
    )
    section = MultilayerViaSection(
        drill_mm=float(drill_mm),
        plating_mm=float(plating_mm),
        pad_mm=float(pad_mm),
        barrel_s_m=sigma_cu,
        layers=layers,
        dielectric_gaps_mm=tuple(gap_list),
    )
    res = evaluate_via_3d_thermomechanical_reliability(
        section,
        current_a=float(current_a),
        refinement=int(refinement),
        thermal_model=thermal_model,  # type: ignore[arg-type]
        ambient_temp_c=float(ambient_temp_c),
        h_conv_w_per_m2k=float(h_conv_w_per_m2k),
        thermal_outer_radius_mm=float(thermal_outer_radius_mm),
        tg_c=float(tg_c),
        cte_z_below_tg_ppm_per_k=float(cte_z_below_tg_ppm_per_k),
        cte_z_above_tg_ppm_per_k=float(cte_z_above_tg_ppm_per_k),
        target_cycles=int(target_cycles),
        t_low_c=float(t_low_c) if t_low_c is not None else None,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_homogenization(
    *,
    board: Any = None,
    layers: Sequence[Mapping[str, Any]] | None = None,
    roi_bounds_mm: tuple[float, float, float, float] | None = None,
    via_count: int = 0,
    via_drill_mm: float = 0.30,
    via_plating_mm: float = 0.025,
    roi_area_mm2: float = 100.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute anisotropic PCB thermal stackup homogenization (board or synthetic stack)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_thermal_homogenization import (
        StackupThermalLayer,
        board_homogenize_thermal_stackup,
        homogenize_pcb_thermal_stackup,
    )

    if board is not None:
        res = board_homogenize_thermal_stackup(board, roi_bounds_mm=roi_bounds_mm)
    else:
        if layers:
            parsed_layers = [
                StackupThermalLayer(
                    name=str(item.get("name", f"L{idx + 1}")),
                    thickness_mm=float(item.get("thickness_mm", 0.035)),
                    copper_fraction=float(item.get("copper_fraction", 0.0)),
                )
                for idx, item in enumerate(layers)
            ]
            assumed = False
        else:
            parsed_layers = [
                StackupThermalLayer("Top", 0.035, copper_fraction=0.6),
                StackupThermalLayer("Prepreg1", 0.20, copper_fraction=0.0),
                StackupThermalLayer("L2_GND", 0.035, copper_fraction=0.95),
                StackupThermalLayer("Core", 1.00, copper_fraction=0.0),
                StackupThermalLayer("L3_PWR", 0.035, copper_fraction=0.85),
                StackupThermalLayer("Prepreg2", 0.20, copper_fraction=0.0),
                StackupThermalLayer("Bottom", 0.035, copper_fraction=0.5),
            ]
            assumed = True
        res = homogenize_pcb_thermal_stackup(
            parsed_layers,
            via_count=int(via_count),
            via_drill_mm=float(via_drill_mm),
            via_plating_mm=float(via_plating_mm),
            roi_area_mm2=float(roi_area_mm2),
            has_assumed_inputs=assumed,
        )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_surge_copper(
    *,
    v_surge_v: float = 1000.0,
    r_gen_ohm: float = 2.0,
    waveform: str = "1_2_50us",
    trace_width_mm: float = 0.50,
    trace_thickness_mm: float = 0.035,
    trace_length_mm: float = 25.0,
    clamp_v_br_v: float = 24.0,
    clamp_r_dyn_ohm: float = 0.5,
    ambient_c: float = 25.0,
    max_temp_c: float = 125.0,
    fusing_margin_factor: float = 0.50,
    duration_us: float = 150.0,
    dt_us: float = 0.1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run coupled IEC 61000-4-5 surge clamp & copper-trace pulse heating screen."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.surge_copper_coupling import (
        SurgeCopperSpec,
        simulate_surge_copper_coupling,
    )

    spec = SurgeCopperSpec(
        v_surge_v=float(v_surge_v),
        r_gen_ohm=float(r_gen_ohm),
        waveform=waveform,  # type: ignore[arg-type]
        trace_width_mm=float(trace_width_mm),
        trace_thickness_mm=float(trace_thickness_mm),
        trace_length_mm=float(trace_length_mm),
        clamp_v_br_v=float(clamp_v_br_v),
        clamp_r_dyn_ohm=float(clamp_r_dyn_ohm),
        ambient_c=float(ambient_c),
        max_temp_c=float(max_temp_c),
        fusing_margin_factor=float(fusing_margin_factor),
    )
    res = simulate_surge_copper_coupling(spec, duration_us=float(duration_us), dt_us=float(dt_us))
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_placement(
    *,
    devices: Sequence[Mapping[str, Any]] | None = None,
    board_bounds_mm: tuple[float, float, float, float] = (0.0, 0.0, 40.0, 40.0),
    min_clearance_mm: float = 2.0,
    k_sheet_w_k: float = 0.05,
    h_total_w_m2k: float = 20.0,
    ambient_c: float = 25.0,
    optimize: bool = True,
    max_iters: int = 60,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute 2.5D thermal mutual-coupling matrix and optional placement optimization."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_placement_advisor import (
        ThermalDevicePlacement,
        compute_thermal_coupling_matrix_2d,
        optimize_thermal_placement,
    )

    if not devices:
        raise ValueError("devices must be a non-empty list")
    parsed = [
        ThermalDevicePlacement(
            refdes=str(d.get("refdes", f"U{i + 1}")),
            x_mm=float(d.get("x_mm", 10.0 + 4.0 * i)),
            y_mm=float(d.get("y_mm", 10.0)),
            power_w=float(d.get("power_w", 0.5)),
            radius_mm=float(d.get("radius_mm", 2.0)),
            movable=bool(d.get("movable", True)),
            max_temp_c=float(d.get("max_temp_c", 105.0)),
        )
        for i, d in enumerate(devices)
    ]
    if optimize:
        res = optimize_thermal_placement(
            parsed,
            board_bounds_mm=board_bounds_mm,
            min_clearance_mm=float(min_clearance_mm),
            k_sheet_w_k=float(k_sheet_w_k),
            h_total_w_m2k=float(h_total_w_m2k),
            ambient_c=float(ambient_c),
            max_iters=int(max_iters),
        )
    else:
        res = compute_thermal_coupling_matrix_2d(
            parsed,
            k_sheet_w_k=float(k_sheet_w_k),
            h_total_w_m2k=float(h_total_w_m2k),
            ambient_c=float(ambient_c),
        )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_sequencing(
    *,
    rails: Sequence[Mapping[str, Any]] | None = None,
    v_bus_v: float = 5.0,
    r_bus_ohm: float = 0.15,
    c_bus_uf: float = 220.0,
    uvlo_v: float = 4.5,
    duration_ms: float = 10.0,
    dt_ms: float = 0.02,
    optimize: bool = False,
    stagger_step_ms: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run multi-rail power-sequencing inrush simulation or stagger optimization."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.power_sequencing_inrush import (
        LoadRailSpec,
        optimize_power_sequence,
        simulate_power_sequencing,
    )

    if not rails:
        raise ValueError("rails must be a non-empty list")
    parsed = [
        LoadRailSpec(
            name=str(r.get("name", f"R{i + 1}")),
            t_enable_ms=float(r.get("t_enable_ms", 0.0)),
            t_ss_ms=float(r.get("t_ss_ms", 0.5)),
            c_load_uf=float(r.get("c_load_uf", 100.0)),
            esr_ohm=float(r.get("esr_ohm", 0.05)),
            r_switch_ohm=float(r.get("r_switch_ohm", 0.05)),
            i_limit_a=float(r.get("i_limit_a", 5.0)),
            i_steady_a=float(r.get("i_steady_a", 0.5)),
        )
        for i, r in enumerate(rails)
    ]
    if optimize:
        res = optimize_power_sequence(
            parsed,
            v_bus_v=float(v_bus_v),
            r_bus_ohm=float(r_bus_ohm),
            c_bus_uf=float(c_bus_uf),
            uvlo_v=float(uvlo_v),
            stagger_step_ms=float(stagger_step_ms),
            dt_ms=float(dt_ms),
        )
    else:
        res = simulate_power_sequencing(
            parsed,
            v_bus_v=float(v_bus_v),
            r_bus_ohm=float(r_bus_ohm),
            c_bus_uf=float(c_bus_uf),
            uvlo_v=float(uvlo_v),
            duration_ms=float(duration_ms),
            dt_ms=float(dt_ms),
        )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_parallel_bus(
    *,
    paths: Sequence[Mapping[str, Any]] | None = None,
    total_current_a: float = 4.0,
    ambient_c: float = 25.0,
    coupling_matrix_k_w: Sequence[Sequence[float]] | None = None,
    evaluate_contingency: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run coupled electro-thermal parallel bus current-sharing and N-1 contingency."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.parallel_bus_sharing import (
        ParallelPathSpec,
        solve_parallel_bus_sharing,
    )

    if not paths:
        raise ValueError("paths must be a non-empty list")
    parsed = [
        ParallelPathSpec(
            name=str(p.get("name", f"P{i + 1}")),
            length_mm=float(p.get("length_mm", 30.0)),
            width_mm=float(p.get("width_mm", 1.0)),
            thickness_mm=float(p.get("thickness_mm", 0.035)),
            r_th_k_w=float(p.get("r_th_k_w", 40.0)),
            extra_r_ohm=float(p.get("extra_r_ohm", 0.0)),
            max_temp_c=float(p.get("max_temp_c", 105.0)),
        )
        for i, p in enumerate(paths)
    ]
    res = solve_parallel_bus_sharing(
        parsed,
        total_current_a=float(total_current_a),
        ambient_c=float(ambient_c),
        coupling_matrix_k_w=coupling_matrix_k_w,
        evaluate_contingency=bool(evaluate_contingency),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_soldermask_effect(
    *,
    width_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er_sub: float = 4.3,
    soldermask_thickness_um: float = 20.0,
    soldermask_er: float = 3.8,
    soldermask_k_w_mk: float = 0.22,
    coating_type: str = "acrylic",
    coating_thickness_um: float = 50.0,
    h_conv_w_m2k: float = 10.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate bare vs solder-mask vs conformal-coating impedance & thermal shift."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.soldermask_coating_effect import (
        evaluate_soldermask_coating_effect,
    )

    res = evaluate_soldermask_coating_effect(
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        thickness_mm=float(thickness_mm),
        er_sub=float(er_sub),
        soldermask_thickness_um=float(soldermask_thickness_um),
        soldermask_er=float(soldermask_er),
        soldermask_k_w_mk=float(soldermask_k_w_mk),
        coating_type=str(coating_type),
        coating_thickness_um=float(coating_thickness_um),
        h_conv_w_m2k=float(h_conv_w_m2k),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_esd_models(
    *,
    hbm_v: float = 2000.0,
    cdm_v: float = 500.0,
    mm_v: float = 200.0,
    dut_v_hold_v: float = 5.0,
    dut_r_on_ohm: float = 2.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compare component-level HBM, CDM, and MM ESD RLC discharge waveforms."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.esd_waveform_suite import compare_esd_models

    res = compare_esd_models(
        hbm_v=float(hbm_v),
        cdm_v=float(cdm_v),
        mm_v=float(mm_v),
        dut_v_hold_v=float(dut_v_hold_v),
        dut_r_on_ohm=float(dut_r_on_ohm),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_relief(
    *,
    pad_diameter_mm: float = 1.2,
    antipad_gap_mm: float = 0.35,
    spoke_width_mm: float = 0.30,
    copper_thickness_mm: float = 0.035,
    current_a: float = 3.0,
    ambient_c: float = 25.0,
    r_th_plane_k_w: float = 25.0,
    max_temp_c: float = 105.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compare solid annular connection vs 4/3/2-spoke thermal relief bridges."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_relief_tradeoff import (
        evaluate_thermal_relief_tradeoff,
    )

    res = evaluate_thermal_relief_tradeoff(
        pad_diameter_mm=float(pad_diameter_mm),
        antipad_gap_mm=float(antipad_gap_mm),
        spoke_width_mm=float(spoke_width_mm),
        copper_thickness_mm=float(copper_thickness_mm),
        current_a=float(current_a),
        ambient_c=float(ambient_c),
        r_th_plane_k_w=float(r_th_plane_k_w),
        max_temp_c=float(max_temp_c),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_via_fill(
    *,
    drill_mm: float = 0.30,
    plating_mm: float = 0.025,
    pad_mm: float = 0.60,
    board_thickness_mm: float = 1.60,
    copper_thickness_mm: float = 0.035,
    current_a: float = 3.0,
    ambient_c: float = 25.0,
    h_conv_w_per_m2k: float = 15.0,
    refinement: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compare five PTH/VIPPO fill materials using coupled 3D cylindrical Q1 FEM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.via_fill_thermal import compare_via_fill_3d

    res = compare_via_fill_3d(
        drill_mm=float(drill_mm),
        plating_mm=float(plating_mm),
        pad_mm=float(pad_mm),
        board_thickness_mm=float(board_thickness_mm),
        copper_thickness_mm=float(copper_thickness_mm),
        current_a=float(current_a),
        ambient_c=float(ambient_c),
        h_conv_w_per_m2k=float(h_conv_w_per_m2k),
        refinement=int(refinement),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_heatsink_fin(
    *,
    base_length_mm: float = 50.0,
    base_width_mm: float = 50.0,
    base_thickness_mm: float = 4.0,
    fin_height_mm: float = 25.0,
    fin_thickness_mm: float = 1.5,
    fin_count: int = 10,
    k_material_w_mk: float = 205.0,
    power_w: float = 15.0,
    ambient_c: float = 25.0,
    air_velocity_m_s: float = 0.0,
    emissivity: float = 0.85,
    contact_r_k_w: float = 0.0,
    source_x_mm: float | None = None,
    source_y_mm: float | None = None,
    optimize: bool = True,
    min_fins: int = 3,
    max_fins: int = 30,
    min_spacing_mm: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate or optimize plate-fin heatsink thermal resistance."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.heatsink_fin_optimizer import (
        PlateFinHeatsinkSpec,
        evaluate_plate_fin_heatsink,
        optimize_fin_count,
    )

    spec = PlateFinHeatsinkSpec(
        base_length_mm=float(base_length_mm),
        base_width_mm=float(base_width_mm),
        base_thickness_mm=float(base_thickness_mm),
        fin_height_mm=float(fin_height_mm),
        fin_thickness_mm=float(fin_thickness_mm),
        fin_count=int(fin_count),
        k_material_w_mk=float(k_material_w_mk),
        power_w=float(power_w),
        ambient_c=float(ambient_c),
        air_velocity_m_s=float(air_velocity_m_s),
        emissivity=float(emissivity),
        contact_r_k_w=float(contact_r_k_w),
        source_x_mm=float(source_x_mm) if source_x_mm is not None else None,
        source_y_mm=float(source_y_mm) if source_y_mm is not None else None,
    )
    if optimize:
        res = optimize_fin_count(
            spec,
            min_fins=int(min_fins),
            max_fins=int(max_fins),
            min_spacing_mm=float(min_spacing_mm),
        )
    else:
        ev = evaluate_plate_fin_heatsink(spec)
        res = {
            "optimal_fin_count": ev["fin_count"],
            "optimal_spacing_mm": ev["fin_spacing_mm"],
            "optimal_r_sa_k_w": ev["r_sa_k_w"],
            "optimal_t_base_c": ev["t_base_c"],
            "optimal": ev,
            "sweep": [],
            "min_spacing_mm": float(min_spacing_mm),
            "confidence_level": ev["confidence_level"],
            "provenance": ev["provenance"],
        }
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_inductor_loss(
    *,
    inductance_uh: float = 4.7,
    dcr_25c_mohm: float = 25.0,
    i_dc_a: float = 5.0,
    delta_i_a: float = 1.5,
    f_sw_khz: float = 500.0,
    i_sat_a: float = 10.0,
    r_th_k_w: float = 22.0,
    ambient_c: float = 25.0,
    core_volume_cm3: float = 0.6,
    core_material: str = "ferrite_power",
    ac_resistance_ratio: float = 2.0,
    duty_cycle: float = 0.5,
    t_max_c: float = 125.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute power inductor saturation, Steinmetz core loss, and self-heating."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.inductor_core_loss import (
        InductorSpec,
        evaluate_inductor_loss_and_thermal,
    )

    spec = InductorSpec(
        inductance_uh=float(inductance_uh),
        dcr_25c_mohm=float(dcr_25c_mohm),
        i_dc_a=float(i_dc_a),
        delta_i_a=float(delta_i_a),
        f_sw_khz=float(f_sw_khz),
        i_sat_a=float(i_sat_a),
        r_th_k_w=float(r_th_k_w),
        ambient_c=float(ambient_c),
        core_volume_cm3=float(core_volume_cm3),
        core_material=core_material,  # type: ignore[arg-type]
        ac_resistance_ratio=float(ac_resistance_ratio),
        duty_cycle=float(duty_cycle),
        t_max_c=float(t_max_c),
    )
    res = evaluate_inductor_loss_and_thermal(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_spreading(
    *,
    plate_x_mm: float = 40.0,
    plate_y_mm: float = 40.0,
    thickness_mm: float = 2.0,
    source_x_mm: float = 6.0,
    source_y_mm: float = 6.0,
    source_cx_mm: float | None = None,
    source_cy_mm: float | None = None,
    k_xy_w_mk: float = 205.0,
    k_z_w_mk: float | None = None,
    h_bottom_w_m2k: float = 50.0,
    bottom_isothermal: bool = False,
    power_w: float = 10.0,
    ambient_c: float = 25.0,
    n_terms: int = 80,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute exact 3D orthotropic analytical spreading resistance."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_spreading_3d import (
        SpreadingPlateSpec,
        solve_thermal_spreading_3d,
    )

    spec = SpreadingPlateSpec(
        plate_x_mm=float(plate_x_mm),
        plate_y_mm=float(plate_y_mm),
        thickness_mm=float(thickness_mm),
        source_x_mm=float(source_x_mm),
        source_y_mm=float(source_y_mm),
        source_cx_mm=float(source_cx_mm) if source_cx_mm is not None else None,
        source_cy_mm=float(source_cy_mm) if source_cy_mm is not None else None,
        k_xy_w_mk=float(k_xy_w_mk),
        k_z_w_mk=float(k_z_w_mk) if k_z_w_mk is not None else None,
        h_bottom_w_m2k=float(h_bottom_w_m2k),
        bottom_isothermal=bool(bottom_isothermal),
        power_w=float(power_w),
        ambient_c=float(ambient_c),
        n_terms=int(n_terms),
    )
    res = solve_thermal_spreading_3d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_decap_synth(
    *,
    z_target_ohm: float = 0.05,
    r_vrm_ohm: float = 0.005,
    l_vrm_nh: float = 80.0,
    c_plane_pf: float = 500.0,
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 2.0e8,
    max_total_caps: int = 40,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize PDN decoupling capacitor bank counts to meet target impedance."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.decap_bank_synthesizer import synthesize_decap_bank

    res = synthesize_decap_bank(
        z_target_ohm=float(z_target_ohm),
        r_vrm_ohm=float(r_vrm_ohm),
        l_vrm_nh=float(l_vrm_nh),
        c_plane_pf=float(c_plane_pf),
        f_min_hz=float(f_min_hz),
        f_max_hz=float(f_max_hz),
        max_total_caps=int(max_total_caps),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_busbar_lorentz(
    *,
    i_peak_a: float | None = None,
    i_rms_sym_a: float = 5000.0,
    r_over_x: float = 0.1,
    bar_thickness_mm: float = 3.0,
    bar_height_mm: float = 15.0,
    spacing_mm: float = 10.0,
    span_mm: float = 80.0,
    support_type: str = "fixed_fixed",
    fault_duration_ms: float = 10.0,
    mains_freq_hz: float = 50.0,
    temper: str = "half_hard",
    ambient_c: float = 25.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute busbar short-circuit Lorentz force, bending stress, modes & I^2*t."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.busbar_lorentz_force import (
        BusbarFaultSpec,
        evaluate_busbar_lorentz_force,
    )

    spec = BusbarFaultSpec(
        i_peak_a=float(i_peak_a) if i_peak_a is not None else None,
        i_rms_sym_a=float(i_rms_sym_a),
        r_over_x=float(r_over_x),
        bar_thickness_mm=float(bar_thickness_mm),
        bar_height_mm=float(bar_height_mm),
        spacing_mm=float(spacing_mm),
        span_mm=float(span_mm),
        support_type=support_type,  # type: ignore[arg-type]
        fault_duration_ms=float(fault_duration_ms),
        mains_freq_hz=float(mains_freq_hz),
        temper=temper,  # type: ignore[arg-type]
        ambient_c=float(ambient_c),
    )
    res = evaluate_busbar_lorentz_force(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pcb_vibration(
    *,
    length_x_mm: float = 100.0,
    width_y_mm: float = 80.0,
    thickness_mm: float = 1.6,
    e_x_gpa: float = 22.0,
    e_y_gpa: float | None = None,
    nu_xy: float = 0.14,
    density_kg_m3: float = 1900.0,
    component_mass_g: float = 0.0,
    boundary: str = "ssss",
    psd_g2_hz: float = 0.04,
    damping_q: float | None = None,
    component_length_mm: float = 15.0,
    component_type: str = "bga",
    switching_freqs_khz: list[float] | tuple[float, ...] | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute PCB flexural modes, Miles RMS response, Steinberg margin & singing risk."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_modal_vibration import (
        PcbVibrationSpec,
        analyze_pcb_modal_vibration,
    )

    sw = tuple(float(f) for f in (switching_freqs_khz or ()))
    spec = PcbVibrationSpec(
        length_x_mm=float(length_x_mm),
        width_y_mm=float(width_y_mm),
        thickness_mm=float(thickness_mm),
        e_x_gpa=float(e_x_gpa),
        e_y_gpa=float(e_y_gpa) if e_y_gpa is not None else None,
        nu_xy=float(nu_xy),
        density_kg_m3=float(density_kg_m3),
        component_mass_g=float(component_mass_g),
        boundary=boundary,  # type: ignore[arg-type]
        psd_g2_hz=float(psd_g2_hz),
        damping_q=float(damping_q) if damping_q is not None else None,
        component_length_mm=float(component_length_mm),
        component_type=component_type,  # type: ignore[arg-type]
        switching_freqs_khz=sw,
    )
    res = analyze_pcb_modal_vibration(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_efield_2d(
    *,
    voltage_v: float = 500.0,
    gap_mm: float = 0.5,
    trace_width_mm: float = 1.0,
    copper_thickness_mm: float = 0.035,
    substrate_thickness_mm: float = 1.6,
    er_substrate: float = 4.4,
    soldermask_thickness_mm: float = 0.025,
    er_soldermask: float = 3.8,
    altitude_m: float = 0.0,
    refinement: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D FVM electrostatics and Paschen air-gap breakdown risk."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.efield_breakdown_2d import (
        EfieldCrossSectionSpec,
        solve_efield_2d_cross_section,
    )

    spec = EfieldCrossSectionSpec(
        voltage_v=float(voltage_v),
        gap_mm=float(gap_mm),
        trace_width_mm=float(trace_width_mm),
        copper_thickness_mm=float(copper_thickness_mm),
        substrate_thickness_mm=float(substrate_thickness_mm),
        er_substrate=float(er_substrate),
        soldermask_thickness_mm=float(soldermask_thickness_mm),
        er_soldermask=float(er_soldermask),
        altitude_m=float(altitude_m),
        refinement=int(refinement),
    )
    res = solve_efield_2d_cross_section(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_dcdc_bode(
    *,
    v_in_v: float = 12.0,
    v_out_v: float = 3.3,
    i_load_a: float = 3.0,
    f_sw_khz: float = 500.0,
    l_uh: float = 4.7,
    dcr_mohm: float = 20.0,
    c_out_uf: float = 100.0,
    esr_mohm: float = 10.0,
    control_mode: str = "voltage_mode",
    current_sense_gain_ohm: float = 0.2,
    slope_comp_factor: float = 1.5,
    target_crossover_khz: float | None = None,
    target_phase_margin_deg: float = 55.0,
    compensator_type: str = "type3",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize Type II/III Buck compensator and compute Bode stability margins."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.dcdc_loop_bode import DcdcLoopSpec, analyze_dcdc_loop_bode

    spec = DcdcLoopSpec(
        v_in_v=float(v_in_v),
        v_out_v=float(v_out_v),
        i_load_a=float(i_load_a),
        f_sw_khz=float(f_sw_khz),
        l_uh=float(l_uh),
        dcr_mohm=float(dcr_mohm),
        c_out_uf=float(c_out_uf),
        esr_mohm=float(esr_mohm),
        control_mode=control_mode,  # type: ignore[arg-type]
        current_sense_gain_ohm=float(current_sense_gain_ohm),
        slope_comp_factor=float(slope_comp_factor),
        target_crossover_khz=(
            float(target_crossover_khz) if target_crossover_khz is not None else None
        ),
        target_phase_margin_deg=float(target_phase_margin_deg),
        compensator_type=compensator_type,  # type: ignore[arg-type]
    )
    res = analyze_dcdc_loop_bode(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_enclosure_thermal(
    *,
    power_w: float = 15.0,
    box_x_mm: float = 150.0,
    box_y_mm: float = 100.0,
    box_z_mm: float = 40.0,
    wall_thickness_mm: float = 2.0,
    wall_material: str = "aluminum",
    pcb_area_cm2: float = 100.0,
    eps_pcb: float = 0.85,
    eps_wall_in: float = 0.85,
    eps_wall_out: float = 0.85,
    ambient_c: float = 25.0,
    ext_air_velocity_m_s: float = 0.0,
    vent_airflow_cfm: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve coupled nonlinear 3-node PCB-to-enclosure steady-state thermal network."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.enclosure_thermal_box import (
        EnclosureThermalSpec,
        solve_enclosure_thermal_box,
    )

    spec = EnclosureThermalSpec(
        power_w=float(power_w),
        box_x_mm=float(box_x_mm),
        box_y_mm=float(box_y_mm),
        box_z_mm=float(box_z_mm),
        wall_thickness_mm=float(wall_thickness_mm),
        wall_material=wall_material,  # type: ignore[arg-type]
        pcb_area_cm2=float(pcb_area_cm2),
        eps_pcb=float(eps_pcb),
        eps_wall_in=float(eps_wall_in),
        eps_wall_out=float(eps_wall_out),
        ambient_c=float(ambient_c),
        ext_air_velocity_m_s=float(ext_air_velocity_m_s),
        vent_airflow_cfm=float(vent_airflow_cfm),
    )
    res = solve_enclosure_thermal_box(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_trace_fuse_1d(
    *,
    length_mm: float = 20.0,
    width_mm: float = 0.5,
    neck_width_mm: float | None = None,
    neck_length_mm: float = 4.0,
    thickness_mm: float = 0.035,
    current_a: float = 20.0,
    duration_ms: float = 10.0,
    dt_ms: float = 0.2,
    n_cells: int = 40,
    ambient_c: float = 25.0,
    end_bc: str = "isothermal",
    h_sub_w_m2k: float = 25.0,
    include_latent_heat: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run 1D nonlinear transient electro-thermal trace & fuse-link PDE solver."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.trace_thermal_fuse_1d import (
        TraceFuse1DSpec,
        simulate_trace_thermal_fuse_1d,
    )

    spec = TraceFuse1DSpec(
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        neck_width_mm=float(neck_width_mm) if neck_width_mm is not None else None,
        neck_length_mm=float(neck_length_mm),
        thickness_mm=float(thickness_mm),
        current_a=float(current_a),
        duration_ms=float(duration_ms),
        dt_ms=float(dt_ms),
        n_cells=int(n_cells),
        ambient_c=float(ambient_c),
        end_bc=end_bc,  # type: ignore[arg-type]
        h_sub_w_m2k=float(h_sub_w_m2k),
        include_latent_heat=bool(include_latent_heat),
    )
    res = simulate_trace_thermal_fuse_1d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_planar_transformer(
    *,
    layer_sequence: list[str] | tuple[str, ...] | None = None,
    turns_per_layer_p: int = 2,
    turns_per_layer_s: int = 2,
    copper_thickness_mm: float = 0.070,
    insulation_thickness_mm: float = 0.15,
    winding_width_mm: float = 8.0,
    mean_turn_length_mm: float = 45.0,
    freq_khz: float = 250.0,
    dv_dt_v_ns: float = 20.0,
    ambient_c: float = 25.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute planar PCB transformer Dowell AC loss, leakage & CM capacitance."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.planar_transformer import (
        PlanarTransformerSpec,
        analyze_planar_transformer,
    )

    seq = tuple(str(s) for s in (layer_sequence or ("P", "S", "P", "S")))
    spec = PlanarTransformerSpec(
        layer_sequence=seq,
        turns_per_layer_p=int(turns_per_layer_p),
        turns_per_layer_s=int(turns_per_layer_s),
        copper_thickness_mm=float(copper_thickness_mm),
        insulation_thickness_mm=float(insulation_thickness_mm),
        winding_width_mm=float(winding_width_mm),
        mean_turn_length_mm=float(mean_turn_length_mm),
        freq_khz=float(freq_khz),
        dv_dt_v_ns=float(dv_dt_v_ns),
        ambient_c=float(ambient_c),
    )
    res = analyze_planar_transformer(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_mosfet_soa(
    *,
    v_ds_v: float = 48.0,
    i_d_a: float = 5.0,
    pulse_width_ms: float = 10.0,
    t_case_c: float = 45.0,
    t_j_max_c: float = 150.0,
    rds_on_max_ohm: float = 0.020,
    i_pkg_max_a: float = 80.0,
    v_ds_max_v: float = 100.0,
    spirito_alpha_a_per_k: float = 0.02,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate power MOSFET linear-mode transient SOA & Spirito instability."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.mosfet_soa_thermal import MosfetSoaSpec, evaluate_mosfet_soa

    spec = MosfetSoaSpec(
        v_ds_v=float(v_ds_v),
        i_d_a=float(i_d_a),
        pulse_width_ms=float(pulse_width_ms),
        t_case_c=float(t_case_c),
        t_j_max_c=float(t_j_max_c),
        rds_on_max_ohm=float(rds_on_max_ohm),
        i_pkg_max_a=float(i_pkg_max_a),
        v_ds_max_v=float(v_ds_max_v),
        spirito_alpha_a_per_k=float(spirito_alpha_a_per_k),
    )
    res = evaluate_mosfet_soa(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_magnetic_shield(
    *,
    layers: list[dict[str, Any]] | None = None,
    field_type: str = "near_magnetic",
    distance_mm: float = 10.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute multilayer planar EM shielding effectiveness & Schelkunoff breakdown."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.magnetic_shielding_2d import (
        EmShieldSpec,
        ShieldLayer,
        analyze_em_shielding,
    )

    raw_layers = layers or [{"material": "mu_metal", "thickness_mm": 0.2}]
    parsed = tuple(
        ShieldLayer(material=str(ly["material"]), thickness_mm=float(ly["thickness_mm"]))
        for ly in raw_layers
    )
    spec = EmShieldSpec(
        layers=parsed,
        field_type=field_type,  # type: ignore[arg-type]
        distance_mm=float(distance_mm),
    )
    res = analyze_em_shielding(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_solder_fatigue(
    *,
    pkg_length_mm: float = 15.0,
    pkg_width_mm: float = 15.0,
    solder_standoff_mm: float = 0.25,
    cte_pcb_ppm_k: float = 16.0,
    cte_pkg_ppm_k: float = 7.0,
    t_min_c: float = -40.0,
    t_max_c: float = 125.0,
    cycles_per_day: float = 24.0,
    solder_alloy: str = "sac305",
    target_field_years: float = 10.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate solder-joint shear fatigue (Engelmaier + Norris-Landzberg)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.solder_joint_fatigue import (
        SolderFatigueSpec,
        evaluate_solder_joint_fatigue,
    )

    spec = SolderFatigueSpec(
        pkg_length_mm=float(pkg_length_mm),
        pkg_width_mm=float(pkg_width_mm),
        solder_standoff_mm=float(solder_standoff_mm),
        cte_pcb_ppm_k=float(cte_pcb_ppm_k),
        cte_pkg_ppm_k=float(cte_pkg_ppm_k),
        t_min_c=float(t_min_c),
        t_max_c=float(t_max_c),
        cycles_per_day=float(cycles_per_day),
        solder_alloy=solder_alloy,  # type: ignore[arg-type]
        target_field_years=float(target_field_years),
    )
    res = evaluate_solder_joint_fatigue(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_board_multiphysics_audit_service(
    board: Any,
    *,
    device_powers_w: dict[str, float] | None = None,
    ambient_c: float = 25.0,
    dx_mm: float = 1.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run integrated real-board thermal, warpage, via-aspect & superposition audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.board_multiphysics_audit import run_board_multiphysics_audit

    res = run_board_multiphysics_audit(
        board,
        device_powers_w=device_powers_w,
        ambient_c=float(ambient_c),
        dx_mm=float(dx_mm),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_bms_thermal(
    *,
    n_parallel: int = 4,
    total_current_a: float = 80.0,
    topology: str = "c_config",
    r_cell_mohm: float = 15.0,
    r_bus_mohm: float = 0.5,
    r_th_cell_k_w: float = 8.0,
    r_th_neighbor_k_w: float = 25.0,
    t_ambient_c: float = 25.0,
    ea_r_k: float = 1800.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve BMS parallel cell-bank DC busbar sharing and steady thermal network."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.bms_cell_thermal import BmsPackSpec, solve_bms_cell_thermal

    spec = BmsPackSpec(
        n_parallel=int(n_parallel),
        total_current_a=float(total_current_a),
        topology=topology,  # type: ignore[arg-type]
        r_cell_mohm=float(r_cell_mohm),
        r_bus_mohm=float(r_bus_mohm),
        r_th_cell_k_w=float(r_th_cell_k_w),
        r_th_neighbor_k_w=float(r_th_neighbor_k_w),
        t_ambient_c=float(t_ambient_c),
        ea_r_k=float(ea_r_k),
    )
    res = solve_bms_cell_thermal(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_led_thermal(
    *,
    i_drive_a: float = 0.7,
    vf_ref_v: float = 3.0,
    dvf_dt_mv_k: float = -2.0,
    rs_ohm: float = 0.35,
    eta_wpe_ref: float = 0.45,
    droop_k: float = 0.18,
    thermal_droop_k_inv: float = 0.0022,
    r_th_jc_k_w: float = 4.0,
    r_th_cs_k_w: float = 1.5,
    r_th_sa_k_w: float = 6.0,
    t_ambient_c: float = 25.0,
    tj_max_c: float = 125.0,
    n_series: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve coupled LED / laser-diode electro-thermal-optical operating point."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.led_electrothermal_optical import (
        LedThermalSpec,
        solve_led_electrothermal_optical,
    )

    spec = LedThermalSpec(
        i_drive_a=float(i_drive_a),
        vf_ref_v=float(vf_ref_v),
        dvf_dt_mv_k=float(dvf_dt_mv_k),
        rs_ohm=float(rs_ohm),
        eta_wpe_ref=float(eta_wpe_ref),
        droop_k=float(droop_k),
        thermal_droop_k_inv=float(thermal_droop_k_inv),
        r_th_jc_k_w=float(r_th_jc_k_w),
        r_th_cs_k_w=float(r_th_cs_k_w),
        r_th_sa_k_w=float(r_th_sa_k_w),
        t_ambient_c=float(t_ambient_c),
        tj_max_c=float(tj_max_c),
        n_series=int(n_series),
    )
    res = solve_led_electrothermal_optical(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_ldo_psrr(
    *,
    v_in_v: float = 5.0,
    v_out_v: float = 3.3,
    i_out_a: float = 0.5,
    i_q_ma: float = 1.5,
    v_dropout_v: float = 0.35,
    v_ripple_in_mv_pp: float = 100.0,
    f_ripple_hz: float = 500.0e3,
    psrr_dc_db: float = 70.0,
    f_psrr_pole_hz: float = 10.0e3,
    c_out_uf: float = 10.0,
    esr_mohm: float = 20.0,
    esl_nh: float = 1.0,
    r_th_ja_k_w: float = 45.0,
    t_ambient_c: float = 25.0,
    tj_max_c: float = 125.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate LDO thermal dissipation, dropout, PSRR ripple, and ESR window."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ldo_thermal_psrr import (
        LdoThermalPsrrSpec,
        analyze_ldo_thermal_psrr,
    )

    spec = LdoThermalPsrrSpec(
        v_in_v=float(v_in_v),
        v_out_v=float(v_out_v),
        i_out_a=float(i_out_a),
        i_q_ma=float(i_q_ma),
        v_dropout_v=float(v_dropout_v),
        v_ripple_in_mv_pp=float(v_ripple_in_mv_pp),
        f_ripple_hz=float(f_ripple_hz),
        psrr_dc_db=float(psrr_dc_db),
        f_psrr_pole_hz=float(f_psrr_pole_hz),
        c_out_uf=float(c_out_uf),
        esr_mohm=float(esr_mohm),
        esl_nh=float(esl_nh),
        r_th_ja_k_w=float(r_th_ja_k_w),
        t_ambient_c=float(t_ambient_c),
        tj_max_c=float(tj_max_c),
    )
    res = analyze_ldo_thermal_psrr(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_ntc_budget(
    *,
    r25_ohm: float = 10000.0,
    beta_k: float = 3950.0,
    r_pullup_ohm: float = 10000.0,
    v_supply_v: float = 3.3,
    adc_bits: int = 12,
    adc_inl_lsb: float = 1.5,
    r_tol_pct: float = 1.0,
    beta_tol_pct: float = 1.0,
    r_pullup_tol_pct: float = 0.1,
    dissipation_mw_k: float = 2.0,
    t_min_c: float = -20.0,
    t_max_c: float = 105.0,
    t_mid_c: float = 25.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate NTC thermistor divider linearization, self-heating & ADC error budget."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ntc_thermistor_budget import (
        NtcBudgetSpec,
        analyze_ntc_thermistor_budget,
    )

    spec = NtcBudgetSpec(
        r25_ohm=float(r25_ohm),
        beta_k=float(beta_k),
        r_pullup_ohm=float(r_pullup_ohm),
        v_supply_v=float(v_supply_v),
        adc_bits=int(adc_bits),
        adc_inl_lsb=float(adc_inl_lsb),
        r_tol_pct=float(r_tol_pct),
        beta_tol_pct=float(beta_tol_pct),
        r_pullup_tol_pct=float(r_pullup_tol_pct),
        dissipation_mw_k=float(dissipation_mw_k),
        t_min_c=float(t_min_c),
        t_max_c=float(t_max_c),
        t_mid_c=float(t_mid_c),
    )
    res = analyze_ntc_thermistor_budget(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_shunt_kelvin(
    *,
    r_shunt_mohm: float = 2.0,
    i_nom_a: float = 30.0,
    tcr_ppm_k: float = 50.0,
    alloy: str = "manganin",
    r_th_ja_k_w: float = 35.0,
    t_ambient_c: float = 25.0,
    delta_t_pads_k: float = 3.0,
    copper_oz: float = 1.0,
    pad_shared_squares: float = 0.35,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate shunt self-heating, 2-wire vs 4-wire Kelvin & Seebeck EMF."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.shunt_kelvin_thermal import (
        ShuntKelvinSpec,
        analyze_shunt_kelvin_thermal,
    )

    spec = ShuntKelvinSpec(
        r_shunt_mohm=float(r_shunt_mohm),
        i_nom_a=float(i_nom_a),
        tcr_ppm_k=float(tcr_ppm_k),
        alloy=alloy,  # type: ignore[arg-type]
        r_th_ja_k_w=float(r_th_ja_k_w),
        t_ambient_c=float(t_ambient_c),
        delta_t_pads_k=float(delta_t_pads_k),
        copper_oz=float(copper_oz),
        pad_shared_squares=float(pad_shared_squares),
    )
    res = analyze_shunt_kelvin_thermal(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_gate_ringing(
    *,
    v_drv_v: float = 12.0,
    v_gs_max_v: float = 20.0,
    v_gs_th_v: float = 2.5,
    l_gate_nh: float = 15.0,
    r_g_ext_ohm: float = 2.2,
    r_g_int_ohm: float = 1.5,
    c_iss_nf: float = 2.5,
    c_gd_pf: float = 150.0,
    dv_dt_v_ns: float = 10.0,
    r_g_off_ohm: float = 4.7,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate gate-drive RLC ringing damping and Miller turn-on risk."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.gate_drive_ringing import (
        GateRingingSpec,
        analyze_gate_drive_ringing,
    )

    spec = GateRingingSpec(
        v_drv_v=float(v_drv_v),
        v_gs_max_v=float(v_gs_max_v),
        v_gs_th_v=float(v_gs_th_v),
        l_gate_nh=float(l_gate_nh),
        r_g_ext_ohm=float(r_g_ext_ohm),
        r_g_int_ohm=float(r_g_int_ohm),
        c_iss_nf=float(c_iss_nf),
        c_gd_pf=float(c_gd_pf),
        dv_dt_v_ns=float(dv_dt_v_ns),
        r_g_off_ohm=float(r_g_off_ohm),
    )
    res = analyze_gate_drive_ringing(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_flyback_snubber(
    *,
    v_in_max_v: float = 375.0,
    v_out_v: float = 12.0,
    v_diode_f_v: float = 0.6,
    turns_ratio_np_ns: float = 8.0,
    i_pk_a: float = 3.5,
    l_leak_uh: float = 18.0,
    f_sw_khz: float = 65.0,
    v_clamp_v: float = 150.0,
    ripple_pct: float = 10.0,
    v_ds_rating_v: float = 650.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Size a flyback RCD clamp snubber and verify exact leakage energy ledger."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.flyback_snubber_rcd import (
        FlybackSnubberSpec,
        analyze_flyback_snubber_rcd,
    )

    spec = FlybackSnubberSpec(
        v_in_max_v=float(v_in_max_v),
        v_out_v=float(v_out_v),
        v_diode_f_v=float(v_diode_f_v),
        turns_ratio_np_ns=float(turns_ratio_np_ns),
        i_pk_a=float(i_pk_a),
        l_leak_uh=float(l_leak_uh),
        f_sw_khz=float(f_sw_khz),
        v_clamp_v=float(v_clamp_v),
        ripple_pct=float(ripple_pct),
        v_ds_rating_v=float(v_ds_rating_v),
    )
    res = analyze_flyback_snubber_rcd(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_poe_magnetics(
    *,
    poe_class: str = "at_30w",
    v_pse_v: float = 50.0,
    cable_loop_ohm: float = 12.5,
    unbalance_pct: float = 5.0,
    bridge_type: str = "diode",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze PoE cable power delivery, DC-bias OCL & transformer heating."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.poe_magnetics_thermal import (
        PoeMagneticsSpec,
        analyze_poe_magnetics,
    )

    spec = PoeMagneticsSpec(
        poe_class=poe_class,  # type: ignore[arg-type]
        v_pse_v=float(v_pse_v),
        cable_loop_ohm=float(cable_loop_ohm),
        unbalance_pct=float(unbalance_pct),
        bridge_type=bridge_type,  # type: ignore[arg-type]
    )
    res = analyze_poe_magnetics(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pfc_bulk(
    *,
    p_out_w: float = 300.0,
    v_ac_rms_v: float = 115.0,
    v_bus_v: float = 400.0,
    v_bus_min_v: float = 300.0,
    c_bulk_uf: float = 220.0,
    esr_mohm: float = 350.0,
    t_ambient_c: float = 45.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze PFC boost bulk-capacitor holdup, ripple RMS current & life."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pfc_boost_harmonic import PfcBoostSpec, analyze_pfc_boost_bulk

    spec = PfcBoostSpec(
        p_out_w=float(p_out_w),
        v_ac_rms_v=float(v_ac_rms_v),
        v_bus_v=float(v_bus_v),
        v_bus_min_v=float(v_bus_min_v),
        c_bulk_uf=float(c_bulk_uf),
        esr_mohm=float(esr_mohm),
        t_ambient_c=float(t_ambient_c),
    )
    res = analyze_pfc_boost_bulk(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_usb_pd_thermal(
    *,
    v_source_v: float = 20.0,
    i_load_a: float = 5.0,
    n_vbus_pins: int = 4,
    degraded_pin_factor: float = 1.0,
    trace_width_mm: float = 2.5,
    copper_oz: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate USB-C PD pin current sharing, trace self-heating & cable drop."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.usb_pd_cable_thermal import (
        UsbPdThermalSpec,
        analyze_usb_pd_thermal,
    )

    spec = UsbPdThermalSpec(
        v_source_v=float(v_source_v),
        i_load_a=float(i_load_a),
        n_vbus_pins=int(n_vbus_pins),
        degraded_pin_factor=float(degraded_pin_factor),
        trace_width_mm=float(trace_width_mm),
        copper_oz=float(copper_oz),
    )
    res = analyze_usb_pd_thermal(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_rogowski_coil(
    *,
    n_turns: int = 40,
    r_in_mm: float = 6.0,
    r_out_mm: float = 14.0,
    pcb_thickness_mm: float = 1.6,
    f_test_khz: float = 50.0,
    i_rms_a: float = 100.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate PCB-embedded Rogowski air-core coil inductance & sensitivity."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_rogowski_current_coil import (
        RogowskiCoilSpec,
        analyze_pcb_rogowski_coil,
    )

    spec = RogowskiCoilSpec(
        n_turns=int(n_turns),
        r_in_mm=float(r_in_mm),
        r_out_mm=float(r_out_mm),
        pcb_thickness_mm=float(pcb_thickness_mm),
        f_test_khz=float(f_test_khz),
        i_rms_a=float(i_rms_a),
    )
    res = analyze_pcb_rogowski_coil(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_fuse_coordination(
    *,
    v_pack_v: float = 48.0,
    r_fault_mohm: float = 80.0,
    fuse_rated_a: float = 15.0,
    fuse_i2t_melt_a2s: float = 35.0,
    fuse_i2t_clear_a2s: float = 95.0,
    trace_width_mm: float = 2.0,
    copper_oz: float = 1.0,
    upstream_i2t_melt_a2s: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate battery fuse-vs-trace I^2t coordination and selectivity."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.battery_fuse_coordination import (
        FuseCoordSpec,
        analyze_fuse_trace_coordination,
    )

    spec = FuseCoordSpec(
        v_pack_v=float(v_pack_v),
        r_fault_mohm=float(r_fault_mohm),
        fuse_rated_a=float(fuse_rated_a),
        fuse_i2t_melt_a2s=float(fuse_i2t_melt_a2s),
        fuse_i2t_clear_a2s=float(fuse_i2t_clear_a2s),
        trace_width_mm=float(trace_width_mm),
        copper_oz=float(copper_oz),
        upstream_i2t_melt_a2s=(
            float(upstream_i2t_melt_a2s) if upstream_i2t_melt_a2s is not None else None
        ),
    )
    res = analyze_fuse_trace_coordination(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_mlcc_acoustic(
    *,
    dielectric: str = "x7r",
    v_ripple_pp_v: float = 2.0,
    f_ripple_khz: float = 4.0,
    board_length_mm: float = 100.0,
    board_width_mm: float = 80.0,
    mirrored_pair: bool = False,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate MLCC piezoelectric acoustic singing coupled with PCB bending mode."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.piezo_mlcc_acoustic import (
        MlccAcousticSpec,
        analyze_mlcc_acoustic_singing,
    )

    spec = MlccAcousticSpec(
        dielectric=dielectric,  # type: ignore[arg-type]
        v_ripple_pp_v=float(v_ripple_pp_v),
        f_ripple_khz=float(f_ripple_khz),
        board_length_mm=float(board_length_mm),
        board_width_mm=float(board_width_mm),
        mirrored_pair=bool(mirrored_pair),
    )
    res = analyze_mlcc_acoustic_singing(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_2d_pde(
    *,
    length_x_mm: float = 80.0,
    width_y_mm: float = 60.0,
    k_x_w_mk: float = 25.0,
    k_y_w_mk: float = 25.0,
    power_w: float = 4.0,
    t_end_s: float = 30.0,
    n_steps: int = 40,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D orthotropic transient PCB heat-diffusion PDE via Backward Euler FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_2d_transient_pde import (
        Thermal2DPdeSpec,
        Thermal2DSource,
        solve_thermal_2d_transient_pde,
    )

    lx = float(length_x_mm)
    ly = float(width_y_mm)
    spec = Thermal2DPdeSpec(
        length_x_mm=lx,
        width_y_mm=ly,
        k_x_w_mk=float(k_x_w_mk),
        k_y_w_mk=float(k_y_w_mk),
        t_end_s=float(t_end_s),
        n_steps=int(n_steps),
        sources=(Thermal2DSource(0.38 * lx, 0.36 * ly, 0.18 * lx, 0.24 * ly, float(power_w)),),
    )
    res = solve_thermal_2d_transient_pde(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_buck_ripple(
    *,
    v_in_v: float = 12.0,
    v_out_v: float = 3.3,
    delta_i_step_a: float = 2.5,
    f_sw_khz: float = 500.0,
    l_uh: float = 4.7,
    c_out_uf: float = 44.0,
    esr_mohm: float = 8.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze synchronous buck output ripple decomposition & load-step overshoot."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.buck_output_ripple_esr import (
        BuckRippleSpec,
        analyze_buck_output_ripple,
    )

    spec = BuckRippleSpec(
        v_in_v=float(v_in_v),
        v_out_v=float(v_out_v),
        delta_i_step_a=float(delta_i_step_a),
        f_sw_khz=float(f_sw_khz),
        l_uh=float(l_uh),
        c_out_uf=float(c_out_uf),
        esr_mohm=float(esr_mohm),
    )
    res = analyze_buck_output_ripple(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_via_array(
    *,
    pad_x_mm: float = 5.0,
    pad_y_mm: float = 5.0,
    via_grid_n: int = 4,
    fill_type: str = "air",
    solder_void_pct: float = 15.0,
    power_w: float = 3.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate QFN exposed-pad thermal via array coupled with 3D spreading."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_thermal_via_3d_array import (
        ThermalViaArraySpec,
        analyze_thermal_via_array,
    )

    spec = ThermalViaArraySpec(
        pad_x_mm=float(pad_x_mm),
        pad_y_mm=float(pad_y_mm),
        via_grid_n=int(via_grid_n),
        fill_type=fill_type,  # type: ignore[arg-type]
        solder_void_pct=float(solder_void_pct),
        power_w=float(power_w),
    )
    res = analyze_thermal_via_array(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_tvs_surge_8_20(
    *,
    v_oc_kv: float = 2.0,
    r_gen_ohm: float = 2.0,
    v_br_v: float = 28.0,
    r_series_ohm: float = 2.2,
    p_ppm_10_1000_w: float = 600.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate IEC 61000-4-5 8/20 us TVS surge clamping & exact energy ledger."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.tvs_surge_iec61000_4_5 import TvsSurgeSpec, analyze_tvs_surge_8_20

    spec = TvsSurgeSpec(
        v_oc_kv=float(v_oc_kv),
        r_gen_ohm=float(r_gen_ohm),
        v_br_v=float(v_br_v),
        r_series_ohm=float(r_series_ohm),
        p_ppm_10_1000_w=float(p_ppm_10_1000_w),
    )
    res = analyze_tvs_surge_8_20(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_inverter_3ph(
    *,
    v_bus_v: float = 48.0,
    i_phase_rms_a: float = 25.0,
    f_pwm_khz: float = 20.0,
    rds_on_25c_mohm: float = 4.5,
    t_ambient_c: float = 40.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate 3-phase inverter SVPWM losses, efficiency & coupled FET Tj."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.motor_inverter_loss_thermal import (
        Inverter3PhSpec,
        analyze_motor_inverter_3ph,
    )

    spec = Inverter3PhSpec(
        v_bus_v=float(v_bus_v),
        i_phase_rms_a=float(i_phase_rms_a),
        f_pwm_khz=float(f_pwm_khz),
        rds_on_25c_mohm=float(rds_on_25c_mohm),
        t_ambient_c=float(t_ambient_c),
    )
    res = analyze_motor_inverter_3ph(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_class_d_filter(
    *,
    v_bus_v: float = 24.0,
    f_pwm_khz: float = 400.0,
    inductance_uh: float = 10.0,
    capacitance_uf: float = 0.68,
    r_load_ohm: float = 4.0,
    mod_scheme: str = "bd",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate Class-D LC reconstruction filter transfer response & losses."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.class_d_lc_filter import ClassDFilterSpec, analyze_class_d_lc_filter

    spec = ClassDFilterSpec(
        v_bus_v=float(v_bus_v),
        f_pwm_khz=float(f_pwm_khz),
        inductance_uh=float(inductance_uh),
        capacitance_uf=float(capacitance_uf),
        r_load_ohm=float(r_load_ohm),
        mod_scheme=mod_scheme,
    )
    res = analyze_class_d_lc_filter(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_solar_string(
    *,
    i_sc_a: float = 9.5,
    v_oc_v: float = 40.0,
    irradiance_w_m2: float = 1000.0,
    t_cell_c: float = 45.0,
    shaded_fraction: float = 0.8,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate single-diode PV string MPPT & bypass-diode shading hotspot."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.solar_mppt_string_thermal import (
        SolarStringSpec,
        analyze_solar_string_thermal,
    )

    spec = SolarStringSpec(
        i_sc_a=float(i_sc_a),
        v_oc_v=float(v_oc_v),
        irradiance_w_m2=float(irradiance_w_m2),
        t_cell_c=float(t_cell_c),
        shaded_fraction=float(shaded_fraction),
    )
    res = analyze_solar_string_thermal(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_llc_fha(
    *,
    v_in_v: float = 400.0,
    v_out_v: float = 48.0,
    p_out_w: float = 500.0,
    f_sw_khz: float = 100.0,
    l_r_uh: float = 35.0,
    l_m_uh: float = 175.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate LLC resonant converter FHA gain, ZVS region & tank stress."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.llc_resonant_fha import LlcResonantSpec, analyze_llc_resonant_fha

    spec = LlcResonantSpec(
        v_in_v=float(v_in_v),
        v_out_v=float(v_out_v),
        p_out_w=float(p_out_w),
        f_sw_khz=float(f_sw_khz),
        l_r_uh=float(l_r_uh),
        l_m_uh=float(l_m_uh),
    )
    res = analyze_llc_resonant_fha(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_wpt_coils(
    *,
    v_tx_rms_v: float = 24.0,
    freq_khz: float = 100.0,
    coupling_k: float = 0.25,
    r_load_ohm: float = 8.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate series-series WPT coupled coils power transfer & efficiency."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.wpt_coupled_coils import WptCoilSpec, analyze_wpt_coupled_coils

    spec = WptCoilSpec(
        v_tx_rms_v=float(v_tx_rms_v),
        freq_khz=float(freq_khz),
        coupling_k=float(coupling_k),
        r_load_ohm=float(r_load_ohm),
    )
    res = analyze_wpt_coupled_coils(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_rtd_pt100(
    *,
    r0_ohm: float = 100.0,
    temp_c: float = 100.0,
    wiring: str = "3wire",
    r_lead_ohm: float = 0.5,
    i_exc_ma: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate IEC 60751 PT100/PT1000 RTD lead compensation & error budget."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.rtd_pt100_compensation import RtdPt100Spec, analyze_rtd_pt100

    spec = RtdPt100Spec(
        r0_ohm=float(r0_ohm),
        temp_c=float(temp_c),
        wiring=wiring,
        r_lead_ohm=float(r_lead_ohm),
        i_exc_ma=float(i_exc_ma),
    )
    res = analyze_rtd_pt100(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermocouple_cjc(
    *,
    tc_type: str = "K",
    t_hot_c: float = 250.0,
    t_cj_c: float = 25.0,
    cjc_err_c: float = 0.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate NIST ITS-90 thermocouple EMF & CJC error budget."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermocouple_cjc_budget import (
        ThermocoupleSpec,
        analyze_thermocouple_cjc,
    )

    spec = ThermocoupleSpec(
        tc_type=tc_type,
        t_hot_c=float(t_hot_c),
        t_cj_c=float(t_cj_c),
        cjc_err_c=float(cjc_err_c),
    )
    res = analyze_thermocouple_cjc(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_bga_ir_em(
    *,
    n_balls: int = 16,
    n_crowded: int = 4,
    crowd_factor: float = 1.6,
    i_total_a: float = 12.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate BGA solder-ball IR drop, Joule heating & Black EM MTTF."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.bga_solder_ir_em import BgaBallIrSpec, analyze_bga_solder_ir_em

    spec = BgaBallIrSpec(
        n_balls=int(n_balls),
        n_crowded=int(n_crowded),
        crowd_factor=float(crowd_factor),
        i_total_a=float(i_total_a),
    )
    res = analyze_bga_solder_ir_em(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_stepper_chopper(
    *,
    v_bus_v: float = 24.0,
    i_target_a: float = 1.5,
    f_chop_khz: float = 32.0,
    decay_mode: str = "mixed",
    rpm_target: float = 600.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate stepper PWM chopper periodic RL ripple & back-EMF limit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.stepper_chopper_ripple import (
        StepperChopperSpec,
        analyze_stepper_chopper_ripple,
    )

    spec = StepperChopperSpec(
        v_bus_v=float(v_bus_v),
        i_target_a=float(i_target_a),
        f_chop_khz=float(f_chop_khz),
        decay_mode=decay_mode,
        rpm_target=float(rpm_target),
    )
    res = analyze_stepper_chopper_ripple(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_flex_bend(
    *,
    bend_radius_mm: float = 2.0,
    total_thickness_mm: float = 0.15,
    cu_thickness_um: float = 18.0,
    foil_type: str = "ra",
    mode: str = "dynamic",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate FPC/rigid-flex bending strain, IPC-2223 & copper fatigue life."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_flex_bend_fatigue import (
        FlexBendSpec,
        analyze_pcb_flex_bend_fatigue,
    )

    spec = FlexBendSpec(
        bend_radius_mm=float(bend_radius_mm),
        total_thickness_mm=float(total_thickness_mm),
        cu_thickness_um=float(cu_thickness_um),
        foil_type=foil_type,
        mode=mode,
    )
    res = analyze_pcb_flex_bend_fatigue(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_electrothermal_2d_fvm(
    *,
    geometry: str = "neck",
    current_a: float = 5.0,
    width_mm: float = 4.0,
    neck_width_mm: float = 1.6,
    cu_thickness_um: float = 35.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve coupled nonlinear 2D steady-state electro-thermal FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.electrothermal_2d_fvm import (
        Electrothermal2DFvmSpec,
        solve_electrothermal_2d_fvm,
    )

    spec = Electrothermal2DFvmSpec(
        geometry=geometry,  # type: ignore[arg-type]
        current_a=float(current_a),
        width_mm=float(width_mm),
        neck_width_mm=float(neck_width_mm),
        cu_thickness_um=float(cu_thickness_um),
    )
    res = solve_electrothermal_2d_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_3d_axi(
    *,
    die_radius_mm: float = 2.0,
    board_radius_mm: float = 20.0,
    power_w: float = 5.0,
    has_thermal_via: bool = True,
    t_end_s: float = 30.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3D axisymmetric (r, z, t) transient thermal-diffusion FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_3d_axi_transient import (
        AxiThermal3DSpec,
        solve_thermal_3d_axi_transient,
    )

    spec = AxiThermal3DSpec(
        die_radius_mm=float(die_radius_mm),
        board_radius_mm=float(board_radius_mm),
        power_w=float(power_w),
        has_thermal_via=bool(has_thermal_via),
        t_end_s=float(t_end_s),
    )
    res = solve_thermal_3d_axi_transient(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_mna_pdn_transient(
    *,
    v_nom_v: float = 1.0,
    c_bulk_uf: float = 220.0,
    c_dec_uf: float = 22.0,
    i_step_a: float = 8.0,
    l_plane_nh: float = 1.2,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve time-domain MNA PDN transient droop via sparse LU."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.mna_pdn_transient_spice import MnaPdnSpec, solve_mna_pdn_transient

    spec = MnaPdnSpec(
        v_nom_v=float(v_nom_v),
        c_bulk_uf=float(c_bulk_uf),
        c_dec_uf=float(c_dec_uf),
        i_step_a=float(i_step_a),
        l_plane_nh=float(l_plane_nh),
    )
    res = solve_mna_pdn_transient(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_eddy_skin_2d(
    *,
    width_mm: float = 0.5,
    thickness_um: float = 70.0,
    gap_mm: float = 0.25,
    freq_khz: float = 5000.0,
    mode: str = "opposite",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D MQS PEEC eddy-current skin & proximity effect."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.eddy_current_2d_skin_fvm import (
        EddySkin2DSpec,
        solve_eddy_current_2d_skin,
    )

    spec = EddySkin2DSpec(
        width_mm=float(width_mm),
        thickness_um=float(thickness_um),
        gap_mm=float(gap_mm),
        freq_khz=float(freq_khz),
        mode=mode,  # type: ignore[arg-type]
    )
    res = solve_eddy_current_2d_skin(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_peec_3d_inductance(
    *,
    n_bars: int = 4,
    length_mm: float = 25.0,
    width_mm: float = 1.0,
    pitch_mm: float = 2.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3D rectangular-bar PEEC partial inductance matrix."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.peec_3d_partial_inductance import (
        Peec3DLoopSpec,
        solve_peec_3d_partial_inductance,
    )

    spec = Peec3DLoopSpec(
        n_bars=int(n_bars),
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        pitch_mm=float(pitch_mm),
    )
    res = solve_peec_3d_partial_inductance(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_stress_2d_fem(
    *,
    length_mm: float = 12.0,
    h_fr4_mm: float = 0.8,
    h_cu_mm: float = 0.1,
    delta_t_c: float = 100.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D plane-stress thermo-mechanical Q1 FEM for Cu/FR-4 strip."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_stress_2d_fem import (
        ThermoMech2DSpec,
        solve_thermal_stress_2d_fem,
    )

    spec = ThermoMech2DSpec(
        length_mm=float(length_mm),
        h_fr4_mm=float(h_fr4_mm),
        h_cu_mm=float(h_cu_mm),
        delta_t_c=float(delta_t_c),
    )
    res = solve_thermal_stress_2d_fem(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_hv_creepage_2d(
    *,
    voltage_v: float = 1000.0,
    gap_mm: float = 1.0,
    mask_thickness_um: float = 0.0,
    er_substrate: float = 4.2,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D variable-permittivity HV creepage & triple-junction E-field."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.poisson_2d_esd_creepage import (
        HvCreepage2DSpec,
        solve_poisson_2d_hv_creepage,
    )

    spec = HvCreepage2DSpec(
        voltage_v=float(voltage_v),
        gap_mm=float(gap_mm),
        mask_thickness_um=float(mask_thickness_um),
        er_substrate=float(er_substrate),
    )
    res = solve_poisson_2d_hv_creepage(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_rectifier_periodic(
    *,
    v_ac_rms_v: float = 12.0,
    topology: str = "bridge",
    c_out_uf: float = 1000.0,
    r_load_ohm: float = 20.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve periodic steady-state nonlinear diode rectifier & RC filter."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.harmonic_balance_diode import (
        RectifierPeriodicSpec,
        solve_harmonic_balance_rectifier,
    )

    spec = RectifierPeriodicSpec(
        v_ac_rms_v=float(v_ac_rms_v),
        topology=topology,  # type: ignore[arg-type]
        c_out_uf=float(c_out_uf),
        r_load_ohm=float(r_load_ohm),
    )
    res = solve_harmonic_balance_rectifier(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_bessel_skin(
    *,
    radius_mm: float = 0.25,
    freq_mhz: float = 500.0,
    mu_r: float = 1.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute exact Bessel/Kelvin cylindrical conductor skin impedance."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.bessel_skin_round_wire import (
        BesselSkinWireSpec,
        analyze_bessel_skin_round_wire,
    )

    spec = BesselSkinWireSpec(
        radius_mm=float(radius_mm),
        freq_mhz=float(freq_mhz),
        mu_r=float(mu_r),
    )
    res = analyze_bessel_skin_round_wire(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_krylov_thermal_rom(
    *,
    nx: int = 20,
    ny: int = 20,
    power_w: float = 4.0,
    rom_order: int = 10,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Build 2D thermal RC system & Arnoldi/Krylov reduced-order model."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.krylov_thermal_rom import (
        KrylovThermalRomSpec,
        solve_krylov_thermal_rom,
    )

    spec = KrylovThermalRomSpec(
        nx=int(nx),
        ny=int(ny),
        power_w=float(power_w),
        rom_order=int(rom_order),
    )
    res = solve_krylov_thermal_rom(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_mag_gap_2d(
    *,
    pole_width_mm: float = 8.0,
    gap_mm: float = 1.0,
    window_height_mm: float = 12.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D magnetic scalar-potential PDE for ferrite air-gap fringing."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.magnetic_gap_fringing_2d import (
        MagGap2DSpec,
        solve_magnetic_gap_fringing_2d,
    )

    spec = MagGap2DSpec(
        pole_width_mm=float(pole_width_mm),
        gap_mm=float(gap_mm),
        window_height_mm=float(window_height_mm),
    )
    res = solve_magnetic_gap_fringing_2d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_gan_commutation(
    *,
    v_bus_v: float = 400.0,
    i_load_a: float = 15.0,
    l_loop_nh: float = 8.0,
    t_fall_ns: float = 4.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Integrate nonlinear GaN/SiC half-bridge commutation stiff ODE."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.gan_halfbridge_commutation_ode import (
        GanCommutationSpec,
        solve_gan_commutation_ode,
    )

    spec = GanCommutationSpec(
        v_bus_v=float(v_bus_v),
        i_load_a=float(i_load_a),
        l_loop_nh=float(l_loop_nh),
        t_fall_ns=float(t_fall_ns),
    )
    res = solve_gan_commutation_ode(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_homog_3d(
    *,
    pitch_mm: float = 1.0,
    cu_plane_fraction: float = 0.08,
    via_radius_mm: float = 0.15,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3D periodic unit-cell FVM orthotropic thermal homogenization."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_via_plane_homog_3d import (
        UnitCellHomog3DSpec,
        solve_thermal_homog_3d,
    )

    spec = UnitCellHomog3DSpec(
        pitch_mm=float(pitch_mm),
        cu_plane_fraction=float(cu_plane_fraction),
        via_radius_mm=float(via_radius_mm),
    )
    res = solve_thermal_homog_3d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pwm_emi_spectrum(
    *,
    v_bus_v: float = 48.0,
    f_sw_khz: float = 200.0,
    duty: float = 0.5,
    t_rise_ns: float = 10.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute trapezoidal PWM conducted EMI harmonic spectrum & Parseval check."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.spwm_emi_spectrum import PwmEmiSpectrumSpec, analyze_pwm_emi_spectrum

    spec = PwmEmiSpectrumSpec(
        v_bus_v=float(v_bus_v),
        f_sw_khz=float(f_sw_khz),
        duty=float(duty),
        t_rise_ns=float(t_rise_ns),
    )
    res = analyze_pwm_emi_spectrum(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_moisture_caf(
    *,
    thickness_mm: float = 1.6,
    exposure_hours: float = 168.0,
    temp_c: float = 85.0,
    rh_pct: float = 85.0,
    bias_v: float = 12.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 1D Fickian PCB moisture uptake PDE & CAF reliability screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_moisture_caf_life import MoistureCafSpec, solve_pcb_moisture_caf

    spec = MoistureCafSpec(
        thickness_mm=float(thickness_mm),
        exposure_hours=float(exposure_hours),
        temp_c=float(temp_c),
        rh_pct=float(rh_pct),
        bias_v=float(bias_v),
    )
    res = solve_pcb_moisture_caf(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_battery_2rc_ecm(
    *,
    capacity_ah: float = 3.0,
    soc_init: float = 0.8,
    i_pulse_a: float = 9.0,
    t_pulse_s: float = 120.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate Li-ion 2-RC Thevenin ECM voltage sag & Bernardi heating."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.battery_pack_rc_ecm import BatteryEcmSpec, analyze_battery_2rc_ecm

    spec = BatteryEcmSpec(
        capacity_ah=float(capacity_ah),
        soc_init=float(soc_init),
        i_pulse_a=float(i_pulse_a),
        t_pulse_s=float(t_pulse_s),
    )
    res = analyze_battery_2rc_ecm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_enclosure_radiosity(
    *,
    plate_x_mm: float = 100.0,
    plate_y_mm: float = 80.0,
    gap_z_mm: float = 15.0,
    t_pcb_c: float = 85.0,
    t_lid_c: float = 35.0,
    t_wall_c: float = 40.0,
    eps_pcb: float = 0.90,
    eps_lid: float = 0.25,
    eps_wall: float = 0.35,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3-zone gray-diffuse enclosure radiative heat transfer."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_radiation_view_factor import (
        EnclosureRadSpec,
        solve_enclosure_radiosity,
    )

    spec = EnclosureRadSpec(
        plate_x_mm=float(plate_x_mm),
        plate_y_mm=float(plate_y_mm),
        gap_z_mm=float(gap_z_mm),
        t_pcb_c=float(t_pcb_c),
        t_lid_c=float(t_lid_c),
        t_wall_c=float(t_wall_c),
        eps_pcb=float(eps_pcb),
        eps_lid=float(eps_lid),
        eps_wall=float(eps_wall),
    )
    res = solve_enclosure_radiosity(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_cmos_runaway(
    *,
    v_dd_v: float = 0.9,
    f_clk_ghz: float = 1.8,
    c_eff_nf: float = 3.0,
    p_leak_ref_w: float = 1.2,
    t_ambient_c: float = 45.0,
    r_th_ja_k_w: float = 2.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze CMOS dynamic + exponential leakage thermal runaway bifurcation."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.cmos_dynamic_power_ir import (
        CmosRunawaySpec,
        analyze_cmos_thermal_runaway,
    )

    spec = CmosRunawaySpec(
        v_dd_v=float(v_dd_v),
        f_clk_ghz=float(f_clk_ghz),
        c_eff_nf=float(c_eff_nf),
        p_leak_ref_w=float(p_leak_ref_w),
        t_ambient_c=float(t_ambient_c),
        r_th_ja_k_w=float(r_th_ja_k_w),
    )
    res = analyze_cmos_thermal_runaway(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_board_via_fix(
    *,
    n_vias: int = 2,
    drill_mm: float = 0.25,
    plating_um: float = 20.0,
    board_thickness_mm: float = 1.6,
    current_a: float = 4.0,
    power_thermal_w: float = 1.5,
    ambient_c: float = 25.0,
    add_vias_delta: int = 4,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run parametric via electro-thermal bottleneck & verified fix re-solve."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.board_via_electrothermal_fix import (
        ViaFixSpec,
        analyze_via_electrothermal_fix,
    )

    spec = ViaFixSpec(
        n_vias=int(n_vias),
        drill_mm=float(drill_mm),
        plating_um=float(plating_um),
        board_thickness_mm=float(board_thickness_mm),
        current_a=float(current_a),
        power_thermal_w=float(power_thermal_w),
        ambient_c=float(ambient_c),
        add_vias_delta=int(add_vias_delta),
    )
    res = analyze_via_electrothermal_fix(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_3d_transient(
    *,
    power_w: float = 4.0,
    tim_thickness_mm: float = 0.25,
    k_tim: float = 3.0,
    duration_s: float = 5.0,
    h_bot_w_m2k: float = 450.0,
    nx: int = 8,
    ny: int = 8,
    n_steps: int = 25,
    uniform_1d_check: bool = False,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve true 3D orthotropic transient heat conduction FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_3d_transient_fvm import (
        Thermal3DTransientSpec,
        solve_thermal_3d_transient_fvm,
    )

    spec = Thermal3DTransientSpec(
        power_w=float(power_w),
        tim_thickness_mm=float(tim_thickness_mm),
        k_tim=float(k_tim),
        duration_s=float(duration_s),
        h_bot_w_m2k=float(h_bot_w_m2k),
        nx=int(nx),
        ny=int(ny),
        n_steps=int(n_steps),
        uniform_1d_check=bool(uniform_1d_check),
    )
    res = solve_thermal_3d_transient_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_adaptive_gci_2d(
    *,
    length_mm: float = 4.0,
    width_mm: float = 2.0,
    neck_length_mm: float = 1.0,
    neck_width_mm: float = 0.6,
    copper_thickness_um: float = 35.0,
    nx_coarse: int = 12,
    ny_coarse: int = 6,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run 3-level Richardson/GCI convergence analysis on a 2D trace neck."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.adaptive_gci_2d_fvm import (
        AdaptiveGci2DSpec,
        solve_adaptive_gci_2d_fvm,
    )

    spec = AdaptiveGci2DSpec(
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        neck_length_mm=float(neck_length_mm),
        neck_width_mm=float(neck_width_mm),
        copper_thickness_um=float(copper_thickness_um),
        nx_coarse=int(nx_coarse),
        ny_coarse=int(ny_coarse),
    )
    res = solve_adaptive_gci_2d_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pulsed_copper_fvm(
    *,
    length_mm: float = 20.0,
    width_mm: float = 0.50,
    thickness_um: float = 35.0,
    pulse_current_a: float = 18.0,
    pulse_ms: float = 10.0,
    h_sub_w_m2k: float = 250.0,
    adiabatic_ends: bool = False,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 1D nonlinear temperature-dependent pulsed copper FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pulsed_copper_nonlinear_fvm import (
        PulsedCopperFvmSpec,
        solve_pulsed_copper_nonlinear_fvm,
    )

    spec = PulsedCopperFvmSpec(
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        thickness_um=float(thickness_um),
        pulse_current_a=float(pulse_current_a),
        pulse_ms=float(pulse_ms),
        h_sub_w_m2k=float(h_sub_w_m2k),
        adiabatic_ends=bool(adiabatic_ends),
    )
    res = solve_pulsed_copper_nonlinear_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_pdn_decap_opt(
    *,
    z_target_ohm: float = 0.050,
    l_spread_nh: float = 0.35,
    max_added: int = 10,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run sensitivity-guided multi-decap PDN impedance optimization."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pdn_decap_closed_loop_opt import (
        PdnDecapOptSpec,
        optimize_pdn_decaps,
    )

    spec = PdnDecapOptSpec(
        z_target_ohm=float(z_target_ohm),
        l_spread_nh=float(l_spread_nh),
        max_added=int(max_added),
    )
    res = optimize_pdn_decaps(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_step_tim_void_3d(
    *,
    power_w: float = 12.0,
    tim_thickness_mm: float = 0.20,
    k_tim: float = 3.5,
    void_area_fraction: float = 0.15,
    pressure_kpa: float = 100.0,
    uniform_1d_check: bool = False,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3D package-TIM-void-pressure contact FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.step_tim_void_3d_fvm import (
        StepTimVoid3DSpec,
        solve_step_tim_void_3d_fvm,
    )

    spec = StepTimVoid3DSpec(
        power_w=float(power_w),
        tim_thickness_mm=float(tim_thickness_mm),
        k_tim=float(k_tim),
        void_area_fraction=float(void_area_fraction),
        pressure_kpa=float(pressure_kpa),
        uniform_1d_check=bool(uniform_1d_check),
    )
    res = solve_step_tim_void_3d_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_via_3d_gci(
    *,
    pitch_mm: float = 1.2,
    board_thickness_mm: float = 1.6,
    drill_radius_mm: float = 0.15,
    plating_um: float = 25.0,
    n_base: int = 6,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run 3D Cartesian conductive FVM via conductance & GCI check."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.via_3d_fem_conductance_convergence import (
        Via3DConductanceSpec,
        solve_via_3d_conductance_gci,
    )

    spec = Via3DConductanceSpec(
        pitch_mm=float(pitch_mm),
        board_thickness_mm=float(board_thickness_mm),
        drill_radius_mm=float(drill_radius_mm),
        plating_um=float(plating_um),
        n_base=int(n_base),
    )
    res = solve_via_3d_conductance_gci(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_foster_cauer_rc(
    *,
    r_poles_k_w: tuple[float, ...] = (0.45, 1.20, 2.80, 4.50),
    tau_poles_s: tuple[float, ...] = (0.002, 0.035, 0.40, 5.0),
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize exact Cauer RC thermal ladder from Foster poles."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_foster_cauer_synthesis import (
        FosterCauerSpec,
        synthesize_foster_to_cauer,
    )

    spec = FosterCauerSpec(
        r_poles_k_w=tuple(float(x) for x in r_poles_k_w),
        tau_poles_s=tuple(float(x) for x in tau_poles_s),
    )
    res = synthesize_foster_to_cauer(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_electrothermal_3d(
    *,
    v_drop_v: float = 0.025,
    cu_thickness_um: float = 70.0,
    h_bot_w_m2k: float = 120.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 3D steady coupled electro-thermal FVM via damped Picard."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.coupled_pcb_electrothermal_3d_picard import (
        ElectroThermal3DSpec,
        solve_electrothermal_3d_picard,
    )

    spec = ElectroThermal3DSpec(
        v_drop_v=float(v_drop_v),
        cu_thickness_um=float(cu_thickness_um),
        h_bot_w_m2k=float(h_bot_w_m2k),
    )
    res = solve_electrothermal_3d_picard(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_signoff_bundle(
    *,
    trace_width_mm: float = 0.35,
    dielectric_h_mm: float = 0.20,
    er: float = 4.2,
    via_current_a: float = 4.0,
    pkg_power_w: float = 10.0,
    tim_void_fraction: float = 0.10,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run unified SI + PDN + Via + TIM 3D multi-physics signoff bundle."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.board_si_pdn_thermal_signoff_bundle import (
        SignoffBundleSpec,
        run_signoff_bundle,
    )

    spec = SignoffBundleSpec(
        trace_width_mm=float(trace_width_mm),
        dielectric_h_mm=float(dielectric_h_mm),
        er=float(er),
        via_current_a=float(via_current_a),
        pkg_power_w=float(pkg_power_w),
        tim_void_fraction=float(tim_void_fraction),
    )
    res = run_signoff_bundle(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_thermal_place_opt(
    *,
    board_x_mm: float = 80.0,
    board_y_mm: float = 60.0,
    h_conv_w_m2k: float = 25.0,
    k_xy_w_mk: float = 22.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Optimize IC placement using 2D FVM Green's thermal-coupling matrix."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.thermal_hotspot_placement_sa_opt import (
        ThermalPlacementOptSpec,
        optimize_thermal_placement,
    )

    spec = ThermalPlacementOptSpec(
        board_x_mm=float(board_x_mm),
        board_y_mm=float(board_y_mm),
        h_conv_w_m2k=float(h_conv_w_m2k),
        k_xy_w_mk=float(k_xy_w_mk),
    )
    res = optimize_thermal_placement(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_power_buck_switch_ode(
    *,
    v_in_v: float = 12.0,
    duty: float = 0.275,
    f_sw_khz: float = 500.0,
    r_load_ohm: float = 1.65,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate cycle-by-cycle switching Buck converter ODE (CCM/DCM)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.spicelike_buck_avg_switch_ode import (
        BuckSwitchOdeSpec,
        solve_buck_switch_ode,
    )

    spec = BuckSwitchOdeSpec(
        v_in_v=float(v_in_v),
        duty=float(duty),
        f_sw_khz=float(f_sw_khz),
        r_load_ohm=float(r_load_ohm),
    )
    res = solve_buck_switch_ode(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


_MULTIPHYSICS_USAGE_LIMITS = (
    "仅整板分析，不可签核；不含器件封装结温模型；结果仅供分析，不写入 PCB"
)


class SolverCancelledError(RuntimeError):
    """Raised when an active multiphysics solve is cancelled via request/job control."""

    error_code = "CANCELLED"


def _is_finite_real_mp(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _normalize_mp_heat_sources(
    workflow: str,
    component_powers_w: Mapping[str, float] | None,
    heat_sources: Sequence[Mapping[str, Any]] | None,
    demo_synthetic: bool | None,
    power_w: float | None,
) -> tuple[Mapping[str, float] | None, Sequence[Mapping[str, Any]] | None, bool | None, float]:
    p_scalar = 3.0 if power_w is None else float(power_w)
    if component_powers_w is not None and heat_sources is not None:
        hs_list = [dict(item) for item in heat_sources]
        if len(component_powers_w) == 0 and len(hs_list) == 0:
            if workflow in {"dc_ir", "electrothermal"}:
                return None, None, demo_synthetic, p_scalar
            return component_powers_w, None, demo_synthetic, p_scalar
        if len(hs_list) == 0:
            return component_powers_w, None, demo_synthetic, p_scalar
        if all(str(item.get("provenance") or "") == "explicit_component" for item in hs_list):
            derived = {
                str(item.get("refdes") or ""): item.get("power_w")
                for item in hs_list
                if item.get("refdes")
            }
            if len(derived) == len(hs_list) and derived == dict(component_powers_w):
                return component_powers_w, None, demo_synthetic, p_scalar
    if workflow in {"dc_ir", "electrothermal"} and component_powers_w is None and heat_sources is not None:
        if len(heat_sources) == 0:
            return None, None, demo_synthetic, p_scalar
    return component_powers_w, heat_sources, demo_synthetic, p_scalar


def _normalize_mp_ports(
    ports: Sequence[Mapping[str, Any]] | None,
    port_mode: str | None,
    allow_auto_ports: bool | None,
) -> tuple[Sequence[Mapping[str, Any]] | None, bool]:
    mode = str(port_mode or "").strip().lower()
    if mode == "auto_exploratory":
        # Preserve auto_exploratory semantics on recompute: never upgrade
        # previously auto-picked coordinates into explicit user ports.
        return None, True
    if mode == "explicit":
        auto = False
    else:
        auto = bool(allow_auto_ports) if allow_auto_ports is not None else False

    if auto and (ports is None or (isinstance(ports, Sequence) and not isinstance(ports, (str, bytes)) and len(ports) == 0)):
        return None, True
    if ports is None:
        return None, auto
    return [dict(p) for p in ports], auto


def _build_unified_mp_result(
    workflow: str,
    raw: dict[str, Any],
    *,
    t_amb_c: float,
) -> tuple[dict[str, Any], bool, str, str, list[str]]:
    res = dict(raw)
    warnings = list(dict.fromkeys(str(w) for w in (raw.get("warnings") or [])))

    if workflow == "steady_thermal":
        t_max = float(raw["t_max_voxel_c"])
        t_rise = float(t_max - t_amb_c)
        res["t_max_c"] = t_max
        res["peak_temp_c"] = t_max
        res["t_rise_k"] = t_rise
        res["temp_rise_k"] = t_rise
        res.setdefault("v_drop_v", None)
        res.setdefault("r_dc_ohm", None)
        res.setdefault("p_joule_w", None)
        res.setdefault("kcl_err_rel", None)
        res["linear_iterations"] = int(raw.get("pcg_iters", 0))
        converged = bool(raw.get("converged", False))
        cons_passed = bool((raw.get("provenance") or {}).get("conservation", {}).get("passed", False))
        conf_level = str((raw.get("provenance") or {}).get("confidence_level", "screen_only"))
    elif workflow == "transient_thermal":
        t_end = float(raw["t_end_max_c"])
        t_peak = float(max(raw.get("t_curve_c") or [t_end]))
        t_rise = float(t_end - t_amb_c)
        res["t_max_c"] = t_end
        res["peak_temp_c"] = t_peak
        res["t_rise_k"] = t_rise
        res["temp_rise_k"] = t_rise
        res.setdefault("v_drop_v", None)
        res.setdefault("r_dc_ohm", None)
        res.setdefault("p_joule_w", None)
        res.setdefault("kcl_err_rel", None)
        avg_iters = float(raw.get("avg_pcg_iters", 0.0))
        n_steps_val = int(raw.get("applied_params", {}).get("n_steps", 1))
        res["pcg_iters"] = int(round(avg_iters))
        res["linear_iterations"] = int(round(avg_iters * n_steps_val))
        converged = bool(raw.get("converged", False))
        cons_passed = bool((raw.get("provenance") or {}).get("conservation", {}).get("passed", False))
        conf_level = str((raw.get("provenance") or {}).get("confidence_level", "screen_only"))
    elif workflow == "dc_ir":
        res["t_max_c"] = None
        res["peak_temp_c"] = None
        res["t_rise_k"] = None
        res["temp_rise_k"] = None
        res.setdefault("energy_err_rel", None)
        res["linear_iterations"] = int(raw.get("pcg_iters", 0))
        converged = bool(raw.get("converged", False))
        cons_passed = bool((raw.get("provenance") or {}).get("conservation", {}).get("passed", False))
        conf_level = str((raw.get("provenance") or {}).get("confidence_level", "screen_only"))
    elif workflow == "electrothermal":
        t_max = float(raw["t_max_c"])
        t_rise = float(t_max - t_amb_c)
        res["peak_temp_c"] = t_max
        res["t_rise_k"] = t_rise
        res["temp_rise_k"] = t_rise
        res["v_drop_v"] = float(raw["v_drop_hot_v"])
        res["r_dc_ohm"] = float(raw["r_hot_ohm"])
        res["picard_iterations"] = int(raw.get("picard_iters", 0))
        res.setdefault("pcg_iters", int(raw.get("picard_iters", 0)))
        converged = bool(raw.get("converged", False))
        cons_passed = bool((raw.get("provenance") or {}).get("conservation", {}).get("passed", False))
        conf_level = str((raw.get("provenance") or {}).get("confidence_level", "screen_only"))
    else:  # bundle3d
        steady = raw["steady"]
        et = raw["electrothermal"]
        t_max = float(steady["t_max_voxel_c"])
        t_rise = float(t_max - t_amb_c)
        res["t_max_c"] = t_max
        res["t_max_voxel_c"] = t_max
        res["peak_temp_c"] = t_max
        res["t_rise_k"] = t_rise
        res["temp_rise_k"] = t_rise
        res["hotspot_mm"] = steady["hotspot_mm"]
        res["hotspot_region"] = steady["hotspot_region"]
        res["v_drop_v"] = float(et["v_drop_hot_v"])
        res["r_dc_ohm"] = float(et["r_hot_ohm"])
        res["p_joule_w"] = float(et["p_joule_w"])
        res["energy_err_rel"] = float(steady["energy_err_rel"])
        res["kcl_err_rel"] = float(et["kcl_err_rel"])
        res["pcg_iters"] = int(steady["pcg_iters"])
        res["stage_timings_s"] = dict(steady.get("stage_timings_s") or {})
        converged = bool(raw.get("all_passed", False))
        cons_passed = converged
        conf_level = "verified" if converged else "unverified"
        if steady.get("source_mode") == "demo_synthetic" or et.get("port_mode") == "auto_exploratory":
            if conf_level == "verified":
                conf_level = "screen_only"

    if not converged or not cons_passed:
        if not converged and "non_converged" not in warnings:
            warnings.append("non_converged")
        verification_basis = "unverified"
    elif conf_level == "screen_only":
        verification_basis = "screen_only"
    else:
        verification_basis = "numerical_conservation"

    res["converged"] = bool(converged and cons_passed)
    res["warnings"] = warnings
    res["verification_basis"] = verification_basis
    return res, bool(converged and cons_passed), verification_basis, conf_level, warnings


def run_power_multiphysics(
    board_or_path: str | Path | Any,
    *,
    workflow: str | None = None,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    power_w: float | None = None,
    demo_synthetic: bool | None = None,
    current_a: float | None = None,
    ports: Sequence[Mapping[str, Any]] | None = None,
    port_mode: str | None = None,
    allow_auto_ports: bool | None = None,
    t_amb_c: float | None = None,
    t_init_c: float | None = None,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    waveform: str | None = None,
    t_end_s: float | None = None,
    n_steps: int | None = None,
    t_on_s: float | None = None,
    duty_cycle: float | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
    time_scheme: str | None = None,
    nx: int | None = None,
    ny: int | None = None,
    grids: tuple[tuple[int, int], ...] | None = None,
    memory_budget_mb: float | None = None,
    low_precision_opt_in: bool | None = None,
    materials: Mapping[str, Any] | None = None,
    tolerances: Mapping[str, Any] | None = None,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
    case_spec: Mapping[str, Any] | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    surface: str = "mcp",
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run unified 3D voxel steady/transient thermal, DC IR, electrothermal, or bundle3d workflow."""
    import json

    from eprjphys.services.board_3d_multiphysics_bundle import run_board_3d_multiphysics_bundle
    from eprjphys.services.board_voxel_3d_case import (
        VALID_WORKFLOWS,
        InputValidationError,
        MemoryBudgetExceededError,
        MultiphysicsCaseSpec,
        _require_positive_finite,
        resolve_board_input,
    )
    from eprjphys.services.board_voxel_3d_electrothermal import (
        solve_board_voxel_3d_dc_ir,
        solve_board_voxel_3d_electrothermal,
    )
    from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
    from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
    from eprjphys.solvers.worker_runner import SolverWorkerError

    spec_obj: MultiphysicsCaseSpec | None = None
    if case_spec is not None:
        spec_obj = MultiphysicsCaseSpec.from_dict(case_spec)

    eff_workflow = str(
        workflow if workflow is not None else (spec_obj.workflow if spec_obj else "steady_thermal")
    ).strip().lower()
    if eff_workflow not in VALID_WORKFLOWS:
        raise InputValidationError(
            f"Unsupported workflow {eff_workflow!r}; expected one of {sorted(VALID_WORKFLOWS)}",
            error_code="INVALID_WORKFLOW",
        )

    spec_mat = dict(spec_obj.materials) if spec_obj else {}
    mat_merged = {**spec_mat, **(dict(materials) if materials is not None else {})}
    k_cu = float(mat_merged.get("k_cu_w_mk", mat_merged.get("k_cu", 385.0)))
    k_fr4_xy = float(mat_merged.get("k_fr4_xy_w_mk", mat_merged.get("k_fr4_xy", 0.8)))
    k_fr4_z = float(mat_merged.get("k_fr4_z_w_mk", mat_merged.get("k_fr4_z", 0.35)))
    rho_cp_cu = float(mat_merged.get("rho_cp_cu_j_m3k", mat_merged.get("rho_cp_cu", 3.45e6)))
    rho_cp_fr4 = float(mat_merged.get("rho_cp_fr4_j_m3k", mat_merged.get("rho_cp_fr4", 1.8e6)))
    sigma_cu_s_m = float(mat_merged.get("sigma_cu_s_m", 5.8e7))
    sigma_fr4_s_m = float(mat_merged.get("sigma_fr4_s_m", 1.0e-12))
    tcr_cu_per_k = float(mat_merged.get("tcr_cu_per_k", 0.00393))
    t_ref_c = float(mat_merged.get("t_ref_c", 25.0))
    copper_thickness_scale = float(mat_merged.get("copper_thickness_scale", 1.0))
    material_basis = str(mat_merged.get("material_basis", "nominal_assumed") or "nominal_assumed")

    spec_tol = dict(spec_obj.tolerances) if spec_obj else {}
    tol_merged = {**spec_tol, **(dict(tolerances) if tolerances is not None else {})}
    linear_tol = float(tol_merged.get("linear_tol", 1e-11 if eff_workflow in {"steady_thermal", "transient_thermal"} else 1e-12))
    linear_max_iter = int(tol_merged.get("linear_max_iter", 1200))
    picard_tol_k = float(tol_merged.get("picard_tol_k", 1e-4))
    max_picard = int(tol_merged.get("max_picard", 20))
    picard_damping = float(tol_merged.get("picard_damping", 0.5))
    energy_rel_tol = float(tol_merged.get("energy_rel_tol", 1e-10))
    kcl_rel_tol = float(tol_merged.get("kcl_rel_tol", 1e-10))

    spec_tb = dict(spec_obj.thermal_boundaries) if spec_obj else {}
    eff_t_amb = float(t_amb_c if t_amb_c is not None else spec_tb.get("t_amb_c", 25.0))
    eff_t_init = (
        float(t_init_c)
        if t_init_c is not None
        else (float(spec_tb["t_init_c"]) if spec_tb.get("t_init_c") is not None else eff_t_amb)
    )
    eff_h_top = float(h_top_w_m2k if h_top_w_m2k is not None else spec_tb.get("h_top_w_m2k", 18.0))
    eff_h_bot = float(h_bot_w_m2k if h_bot_w_m2k is not None else spec_tb.get("h_bot_w_m2k", 18.0))

    spec_wf = dict(spec_obj.waveform) if spec_obj else {}
    eff_waveform = str(waveform if waveform is not None else spec_wf.get("kind", "step"))
    if t_end_s is not None:
        eff_t_end = _require_positive_finite(t_end_s, "t_end_s", error_code="INVALID_TIME_END")
    elif eff_workflow in {"transient_thermal", "bundle3d"} and spec_wf.get("t_end_s") is not None:
        eff_t_end = _require_positive_finite(
            spec_wf.get("t_end_s"), "t_end_s", error_code="INVALID_TIME_END"
        )
    else:
        eff_t_end = 12.0

    if n_steps is not None:
        if isinstance(n_steps, bool) or not isinstance(n_steps, int) or n_steps < 1:
            raise InputValidationError(
                f"n_steps must be an integer >= 1, got {n_steps!r}",
                error_code="INVALID_TIME_STEPS",
            )
        eff_n_steps = int(n_steps)
    elif eff_workflow in {"transient_thermal", "bundle3d"} and spec_wf.get("n_steps") is not None:
        raw_spec_steps = spec_wf.get("n_steps")
        if isinstance(raw_spec_steps, bool) or not isinstance(raw_spec_steps, int) or raw_spec_steps < 1:
            raise InputValidationError(
                f"n_steps must be an integer >= 1, got {raw_spec_steps!r}",
                error_code="INVALID_TIME_STEPS",
            )
        eff_n_steps = int(raw_spec_steps)
    else:
        eff_n_steps = 12
    eff_t_on = t_on_s if t_on_s is not None else spec_wf.get("t_on_s")
    eff_duty = duty_cycle if duty_cycle is not None else spec_wf.get("duty_cycle")
    eff_segments = segments if segments is not None else (spec_wf.get("segments") or None)

    spec_mesh = dict(spec_obj.mesh) if spec_obj else {}
    eff_nx = int(nx if nx is not None else spec_mesh.get("nx", 24 if eff_workflow != "bundle3d" else 12))
    eff_ny = int(ny if ny is not None else spec_mesh.get("ny", 24 if eff_workflow != "bundle3d" else 12))
    eff_time_scheme = str(
        time_scheme if time_scheme is not None else spec_mesh.get("time_scheme", "backward_euler")
    )
    eff_mem_budget = float(
        memory_budget_mb if memory_budget_mb is not None else spec_mesh.get("memory_budget_mb", 2048.0)
    )
    eff_low_prec = bool(
        low_precision_opt_in
        if low_precision_opt_in is not None
        else spec_mesh.get("low_precision_opt_in", False)
    )

    spec_el = dict(spec_obj.electrical) if spec_obj else {}
    eff_current = float(
        current_a
        if current_a is not None
        else spec_el.get("current_a", 2.0 if eff_workflow in {"dc_ir", "electrothermal", "bundle3d"} else 0.0)
    )
    eff_port_mode = port_mode if port_mode is not None else spec_el.get("port_mode")
    raw_ports = ports if ports is not None else spec_el.get("ports")
    eff_ports, eff_allow_auto_ports = _normalize_mp_ports(raw_ports, eff_port_mode, allow_auto_ports)
    eff_comparison_regions: Sequence[Mapping[str, Any]] | None = (
        [dict(r) for r in comparison_regions]
        if comparison_regions is not None
        else (
            [dict(r) for r in spec_obj.comparison_regions]
            if spec_obj is not None and spec_obj.comparison_regions
            else None
        )
    )

    eff_comp_powers = component_powers_w
    eff_heat_sources = heat_sources
    eff_demo_synthetic = demo_synthetic
    eff_power_w = power_w
    if eff_comp_powers is None and eff_heat_sources is None and spec_obj is not None:
        if spec_obj.heat_sources:
            eff_heat_sources = [dict(item) for item in spec_obj.heat_sources]
            if all(str(item.get("provenance") or "") == "demo_synthetic" for item in eff_heat_sources):
                if eff_demo_synthetic is None:
                    eff_demo_synthetic = True
                if eff_power_w is None and eff_heat_sources[0].get("power_w") is not None:
                    eff_power_w = float(eff_heat_sources[0]["power_w"])
            elif eff_demo_synthetic is None:
                eff_demo_synthetic = False
        elif eff_workflow in {"dc_ir", "electrothermal"} or eff_waveform == "cooling":
            eff_heat_sources = []

    eff_comp_powers, eff_heat_sources, eff_demo_synthetic, eff_power_scalar = _normalize_mp_heat_sources(
        eff_workflow,
        eff_comp_powers,
        eff_heat_sources,
        eff_demo_synthetic,
        eff_power_w,
    )

    req_params_snapshot = {
        "workflow": eff_workflow,
        "nx": eff_nx,
        "ny": eff_ny,
        "power_w": eff_power_scalar,
        "current_a": eff_current,
        "t_amb_c": eff_t_amb,
        "t_init_c": eff_t_init,
        "h_top_w_m2k": eff_h_top,
        "h_bot_w_m2k": eff_h_bot,
        "waveform": eff_waveform,
        "t_end_s": eff_t_end,
        "n_steps": eff_n_steps,
        "time_scheme": eff_time_scheme,
        "memory_budget_mb": eff_mem_budget,
        "low_precision_opt_in": eff_low_prec,
    }

    try:
        if eff_workflow == "steady_thermal":
            raw = solve_board_voxel_3d_thermal(
                board_or_path,
                nx=eff_nx,
                ny=eff_ny,
                power_w=eff_power_scalar,
                h_top_w_m2k=eff_h_top,
                h_bot_w_m2k=eff_h_bot,
                t_amb_c=eff_t_amb,
                k_cu=k_cu,
                k_fr4_xy=k_fr4_xy,
                k_fr4_z=k_fr4_z,
                copper_thickness_scale=copper_thickness_scale,
                component_powers_w=eff_comp_powers,
                heat_sources=eff_heat_sources,
                demo_synthetic=eff_demo_synthetic,
                linear_tol=linear_tol,
                linear_max_iter=linear_max_iter,
                energy_rel_tol=energy_rel_tol,
                memory_budget_mb=eff_mem_budget,
                low_precision_opt_in=eff_low_prec,
                comparison_regions=eff_comparison_regions,
                board_sha256=board_sha256,
                board_filename=board_filename,
                board_index=board_index,
                material_basis=material_basis,
            )
            out_case_spec = raw["case_spec"]
        elif eff_workflow == "transient_thermal":
            raw = solve_board_voxel_3d_transient(
                board_or_path,
                nx=eff_nx,
                ny=eff_ny,
                power_w=eff_power_scalar,
                t_end_s=eff_t_end,
                n_steps=eff_n_steps,
                h_top_w_m2k=eff_h_top,
                h_bot_w_m2k=eff_h_bot,
                t_amb_c=eff_t_amb,
                t_init_c=eff_t_init,
                k_cu=k_cu,
                k_fr4_xy=k_fr4_xy,
                k_fr4_z=k_fr4_z,
                rho_cp_cu=rho_cp_cu,
                rho_cp_fr4=rho_cp_fr4,
                copper_thickness_scale=copper_thickness_scale,
                component_powers_w=eff_comp_powers,
                heat_sources=eff_heat_sources,
                demo_synthetic=eff_demo_synthetic,
                waveform=eff_waveform,
                duty_cycle=eff_duty,
                t_on_s=eff_t_on,
                segments=eff_segments,
                time_scheme=eff_time_scheme,
                linear_tol=linear_tol,
                linear_max_iter=linear_max_iter,
                energy_rel_tol=energy_rel_tol,
                memory_budget_mb=eff_mem_budget,
                low_precision_opt_in=eff_low_prec,
                comparison_regions=eff_comparison_regions,
                board_sha256=board_sha256,
                board_filename=board_filename,
                board_index=board_index,
                material_basis=material_basis,
            )
            out_case_spec = raw["case_spec"]
        elif eff_workflow == "dc_ir":
            raw = solve_board_voxel_3d_dc_ir(
                board_or_path,
                nx=eff_nx,
                ny=eff_ny,
                current_a=eff_current,
                t_ref_c=t_ref_c,
                sigma_cu_s_m=sigma_cu_s_m,
                sigma_fr4_s_m=sigma_fr4_s_m,
                copper_thickness_scale=copper_thickness_scale,
                ports=eff_ports,
                allow_auto_ports=eff_allow_auto_ports,
                linear_tol=linear_tol,
                linear_max_iter=linear_max_iter,
                kcl_rel_tol=kcl_rel_tol,
                memory_budget_mb=eff_mem_budget,
                low_precision_opt_in=eff_low_prec,
                comparison_regions=eff_comparison_regions,
                board_sha256=board_sha256,
                board_filename=board_filename,
                board_index=board_index,
                material_basis=material_basis,
            )
            out_case_spec = raw["case_spec"]
        elif eff_workflow == "electrothermal":
            raw = solve_board_voxel_3d_electrothermal(
                board_or_path,
                nx=eff_nx,
                ny=eff_ny,
                current_a=eff_current,
                h_top_w_m2k=eff_h_top,
                h_bot_w_m2k=eff_h_bot,
                t_amb_c=eff_t_amb,
                t_ref_c=t_ref_c,
                tcr_cu_per_k=tcr_cu_per_k,
                k_cu=k_cu,
                k_fr4_xy=k_fr4_xy,
                k_fr4_z=k_fr4_z,
                sigma_cu_s_m=sigma_cu_s_m,
                sigma_fr4_s_m=sigma_fr4_s_m,
                copper_thickness_scale=copper_thickness_scale,
                component_powers_w=eff_comp_powers,
                heat_sources=eff_heat_sources,
                demo_synthetic=bool(eff_demo_synthetic) if eff_demo_synthetic is not None else False,
                ports=eff_ports,
                allow_auto_ports=eff_allow_auto_ports,
                max_picard=max_picard,
                tol_t_k=picard_tol_k,
                picard_damping=picard_damping,
                linear_tol=linear_tol,
                linear_max_iter=linear_max_iter,
                energy_rel_tol=energy_rel_tol,
                kcl_rel_tol=kcl_rel_tol,
                memory_budget_mb=eff_mem_budget,
                low_precision_opt_in=eff_low_prec,
                comparison_regions=eff_comparison_regions,
                board_sha256=board_sha256,
                board_filename=board_filename,
                board_index=board_index,
                material_basis=material_basis,
            )
            out_case_spec = raw["case_spec"]
        else:  # bundle3d
            raw = run_board_3d_multiphysics_bundle(
                board_or_path,
                nx=eff_nx,
                ny=eff_ny,
                power_w=eff_power_scalar,
                current_a=eff_current,
                t_end_s=eff_t_end,
                n_steps=eff_n_steps,
                grids=grids,
                h_top_w_m2k=eff_h_top,
                h_bot_w_m2k=eff_h_bot,
                t_amb_c=eff_t_amb,
                t_init_c=eff_t_init,
                k_cu=k_cu,
                k_fr4_xy=k_fr4_xy,
                k_fr4_z=k_fr4_z,
                rho_cp_cu=rho_cp_cu,
                rho_cp_fr4=rho_cp_fr4,
                sigma_cu_s_m=sigma_cu_s_m,
                sigma_fr4_s_m=sigma_fr4_s_m,
                tcr_cu_per_k=tcr_cu_per_k,
                t_ref_c=t_ref_c,
                copper_thickness_scale=copper_thickness_scale,
                component_powers_w=eff_comp_powers,
                heat_sources=eff_heat_sources,
                demo_synthetic=eff_demo_synthetic,
                ports=eff_ports,
                allow_auto_ports=eff_allow_auto_ports,
                waveform=eff_waveform,
                t_on_s=eff_t_on,
                duty_cycle=eff_duty,
                segments=eff_segments,
                time_scheme=eff_time_scheme,
                linear_tol=linear_tol,
                linear_max_iter=linear_max_iter,
                picard_tol_k=picard_tol_k,
                max_picard=max_picard,
                picard_damping=picard_damping,
                energy_rel_tol=energy_rel_tol,
                kcl_rel_tol=kcl_rel_tol,
                memory_budget_mb=eff_mem_budget,
                low_precision_opt_in=eff_low_prec,
                board_sha256=board_sha256,
                board_filename=board_filename,
                board_index=board_index,
                material_basis=material_basis,
            )
            out_case_spec = raw["case_spec"]
    except (SolverCancelledError, SolverWorkerError) as exc:
        if isinstance(exc, SolverCancelledError) or getattr(exc, "error_code", None) == "CANCELLED":
            return _seal_power_payload(
                {
                    "ok": False,
                    "run_state": "cancelled",
                    "workflow": eff_workflow,
                    "error_code": "CANCELLED",
                    "error": "求解已取消。",
                    "user_message": "求解已取消。",
                    "converged": False,
                    "completeness": "partial",
                    "verification_basis": "unverified",
                    "usage_limits": _MULTIPHYSICS_USAGE_LIMITS,
                    "warnings": ["solver_cancelled"],
                    "case_spec": dict(case_spec) if case_spec is not None else {},
                    "case_digest": str((case_spec or {}).get("case_digest") or ""),
                    "requested_params": req_params_snapshot,
                    "applied_params": {},
                    "result": {},
                },
                surface=surface,
            )
        raise
    except MemoryBudgetExceededError as exc:
        exc.error_code = "MEMORY_BUDGET_EXCEEDED"  # type: ignore[attr-defined]
        exc.user_message = str(exc)  # type: ignore[attr-defined]
        raise
    except InputValidationError as exc:
        if not hasattr(exc, "user_message"):
            exc.user_message = str(exc)  # type: ignore[attr-defined]
        raise

    unified_result, converged, verification_basis, _conf, warnings = _build_unified_mp_result(
        eff_workflow, raw, t_amb_c=eff_t_amb
    )
    case_digest = str(out_case_spec.get("case_digest") or "")

    src_mode = str(raw.get("source_mode") or (raw.get("steady") or {}).get("source_mode") or "")
    p_mode = str(raw.get("port_mode") or (raw.get("electrothermal") or {}).get("port_mode") or "")
    if (
        src_mode == "demo_synthetic"
        or p_mode == "auto_exploratory"
        or material_basis == "nominal_assumed"
        or "low_precision_opt_in_applied" in warnings
    ):
        completeness = "partial"
    else:
        completeness = "complete"

    unified_result["case_spec"] = out_case_spec
    unified_result["case_digest"] = case_digest
    unified_result["completeness"] = completeness

    payload = {
        "ok": True,
        "run_state": "completed",
        "workflow": eff_workflow,
        "board": raw.get("board"),
        "converged": converged,
        "completeness": completeness,
        "verification_basis": verification_basis,
        "usage_limits": _MULTIPHYSICS_USAGE_LIMITS,
        "warnings": warnings,
        "case_spec": out_case_spec,
        "case_digest": case_digest,
        "requested_params": dict(raw.get("requested_params") or req_params_snapshot),
        "applied_params": dict(raw.get("applied_params") or {}),
        "result": unified_result,
    }
    sealed = _seal_power_payload(payload, surface=surface)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(sealed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sealed


def _coerce_float_if_num(val: Any) -> Any:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return val


def _normalize_case_spec_json_types(raw_spec: Mapping[str, Any]) -> dict[str, Any]:
    """Restore Python float types on whole-number floats stripped by JS JSON.stringify."""
    out = dict(raw_spec)
    if isinstance(out.get("board"), Mapping):
        b = dict(out["board"])
        if isinstance(b.get("bounds_mm"), list):
            b["bounds_mm"] = [_coerce_float_if_num(v) for v in b["bounds_mm"]]
        if isinstance(b.get("stackup"), list):
            b["stackup"] = [
                {**ly, "thickness_m": _coerce_float_if_num(ly.get("thickness_m"))}
                if isinstance(ly, Mapping)
                else ly
                for ly in b["stackup"]
            ]
        out["board"] = b

    if isinstance(out.get("materials"), Mapping):
        mat = dict(out["materials"])
        for k in (
            "k_cu_w_mk",
            "k_fr4_xy_w_mk",
            "k_fr4_z_w_mk",
            "rho_cp_cu_j_m3k",
            "rho_cp_fr4_j_m3k",
            "sigma_cu_s_m",
            "sigma_fr4_s_m",
            "tcr_cu_per_k",
            "t_ref_c",
            "copper_thickness_scale",
        ):
            if k in mat:
                mat[k] = _coerce_float_if_num(mat[k])
        out["materials"] = mat

    if isinstance(out.get("heat_sources"), list):
        hs_out = []
        for item in out["heat_sources"]:
            if isinstance(item, Mapping):
                d = dict(item)
                for k in ("power_w", "x_mm", "y_mm", "width_mm", "height_mm", "radius_mm", "x0_mm", "y0_mm", "x1_mm", "y1_mm"):
                    if k in d:
                        d[k] = _coerce_float_if_num(d[k])
                hs_out.append(d)
            else:
                hs_out.append(item)
        out["heat_sources"] = hs_out

    if isinstance(out.get("electrical"), Mapping):
        el = dict(out["electrical"])
        if "current_a" in el:
            el["current_a"] = _coerce_float_if_num(el["current_a"])
        if isinstance(el.get("ports"), list):
            ports_out = []
            for p in el["ports"]:
                if isinstance(p, Mapping):
                    pd = dict(p)
                    for k in ("x_mm", "y_mm"):
                        if k in pd:
                            pd[k] = _coerce_float_if_num(pd[k])
                    ports_out.append(pd)
                else:
                    ports_out.append(p)
            el["ports"] = ports_out
        out["electrical"] = el

    if isinstance(out.get("thermal_boundaries"), Mapping):
        tb = dict(out["thermal_boundaries"])
        for k in ("t_amb_c", "t_init_c", "h_top_w_m2k", "h_bot_w_m2k"):
            if k in tb:
                tb[k] = _coerce_float_if_num(tb[k])
        out["thermal_boundaries"] = tb

    if isinstance(out.get("waveform"), Mapping):
        wf = dict(out["waveform"])
        for k in ("t_end_s", "duty_cycle", "t_on_s"):
            if k in wf and wf[k] is not None:
                wf[k] = _coerce_float_if_num(wf[k])
        if isinstance(wf.get("segments"), list):
            segs_out = []
            for seg in wf["segments"]:
                if isinstance(seg, Mapping):
                    sd = dict(seg)
                    for k in ("t_start_s", "t_end_s", "power_w", "scale"):
                        if k in sd:
                            sd[k] = _coerce_float_if_num(sd[k])
                    segs_out.append(sd)
                else:
                    segs_out.append(seg)
            wf["segments"] = segs_out
        out["waveform"] = wf

    if isinstance(out.get("mesh"), Mapping):
        m = dict(out["mesh"])
        if "memory_budget_mb" in m:
            m["memory_budget_mb"] = _coerce_float_if_num(m["memory_budget_mb"])
        out["mesh"] = m

    if isinstance(out.get("tolerances"), Mapping):
        tol = dict(out["tolerances"])
        for k in ("linear_tol", "picard_tol_k", "picard_damping", "energy_rel_tol", "kcl_rel_tol"):
            if k in tol:
                tol[k] = _coerce_float_if_num(tol[k])
        out["tolerances"] = tol

    if isinstance(out.get("comparison_regions"), list):
        regs_out = []
        for reg in out["comparison_regions"]:
            if isinstance(reg, Mapping):
                rd = dict(reg)
                for k in ("x_mm", "y_mm", "radius_mm"):
                    if k in rd:
                        rd[k] = _coerce_float_if_num(rd[k])
                regs_out.append(rd)
            else:
                regs_out.append(reg)
        out["comparison_regions"] = regs_out

    return out


def recompute_power_multiphysics_case(
    board_or_path: str | Path | Any,
    case_payload: Mapping[str, Any] | str | Path,
    *,
    original_result: Mapping[str, Any] | None = None,
    case_digest: str | None = None,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int | None = None,
    surface: str = "mcp",
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Recompute an exported MultiphysicsCaseSpec and compare side-by-side without mixing cases."""
    import json
    import re

    from eprjphys.services.board_voxel_3d_case import (
        InputValidationError,
        MultiphysicsCaseSpec,
        resolve_board_input,
    )

    parsed_payload: Mapping[str, Any]
    if isinstance(case_payload, Path):
        if not case_payload.is_file():
            raise InputValidationError(f"Case file not found: {case_payload}", error_code="CASE_NOT_FOUND")
        try:
            loaded = json.loads(case_payload.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InputValidationError(f"Corrupt case file JSON: {exc}", error_code="INVALID_CASE_SPEC") from exc
        if not isinstance(loaded, Mapping):
            raise InputValidationError("Case payload JSON must be an object", error_code="INVALID_CASE_SPEC")
        parsed_payload = loaded
    elif isinstance(case_payload, str):
        stripped = case_payload.strip()
        if not stripped:
            raise InputValidationError("Empty case payload", error_code="INVALID_CASE_SPEC")
        if stripped.startswith(("{", "[")):
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise InputValidationError(f"Corrupt case JSON: {exc}", error_code="INVALID_CASE_SPEC") from exc
            if not isinstance(loaded, Mapping):
                raise InputValidationError("Case payload JSON must be an object", error_code="INVALID_CASE_SPEC")
            parsed_payload = loaded
        else:
            p = Path(case_payload)
            if not p.is_file():
                raise InputValidationError(f"Case file not found: {p}", error_code="CASE_NOT_FOUND")
            try:
                loaded = json.loads(p.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise InputValidationError(f"Corrupt case file JSON: {exc}", error_code="INVALID_CASE_SPEC") from exc
            if not isinstance(loaded, Mapping):
                raise InputValidationError("Case payload JSON must be an object", error_code="INVALID_CASE_SPEC")
            parsed_payload = loaded
    elif isinstance(case_payload, Mapping):
        parsed_payload = case_payload
    else:
        raise InputValidationError("Invalid case payload type", error_code="INVALID_CASE_SPEC")

    if not parsed_payload:
        raise InputValidationError("Empty case payload", error_code="INVALID_CASE_SPEC")

    raw_case_spec = parsed_payload.get("case_spec") if isinstance(parsed_payload.get("case_spec"), Mapping) else parsed_payload
    normalized_case_spec = _normalize_case_spec_json_types(raw_case_spec) if raw_case_spec else raw_case_spec
    orig_spec = MultiphysicsCaseSpec.from_dict(normalized_case_spec)
    expected_canonical_digest = orig_spec.compute_digest()
    raw_digest_candidate = (
        case_digest
        if case_digest is not None
        else (parsed_payload.get("case_digest") or raw_case_spec.get("case_digest") or "")
    )
    orig_digest_raw = str(raw_digest_candidate).strip()

    eff_board_index = int(orig_spec.board.get("board_index", 0) or 0) if board_index is None else int(board_index)
    board_obj, board_meta = resolve_board_input(
        board_or_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=eff_board_index,
    )
    actual_board_sha = str(board_meta.get("file_sha256") or "")
    expected_board_sha = str(orig_spec.board.get("file_sha256") or "")
    board_sha256_match = bool(
        expected_board_sha and actual_board_sha and expected_board_sha == actual_board_sha
    )

    orig_port_mode = str(orig_spec.electrical.get("port_mode") or "").strip().lower()
    recompute_allow_auto = True if orig_port_mode == "auto_exploratory" else None
    recompute_ports = None if orig_port_mode == "auto_exploratory" else orig_spec.electrical.get("ports")

    recomputed_env = run_power_multiphysics(
        board_obj,
        case_spec=orig_spec.to_dict(),
        ports=recompute_ports,
        port_mode=orig_spec.electrical.get("port_mode"),
        allow_auto_ports=recompute_allow_auto,
        board_sha256=actual_board_sha,
        board_filename=board_meta["filename"],
        board_index=eff_board_index,
        surface=surface,
    )
    if recomputed_env.get("run_state") == "cancelled" or not recomputed_env.get("ok"):
        return recomputed_env

    recomputed_res = dict(recomputed_env["result"])
    new_digest = str(recomputed_env["case_digest"])
    is_sha256 = bool(re.fullmatch(r"[0-9a-fA-F]{64}", orig_digest_raw))
    matches_digest = (
        is_sha256
        and (orig_digest_raw.lower() == expected_canonical_digest.lower() == new_digest.lower())
        and board_sha256_match
    )

    orig_summary = dict(
        original_result
        or parsed_payload.get("result_summary")
        or parsed_payload.get("result")
        or {}
    )
    metric_keys = (
        "peak_temp_c",
        "temp_rise_k",
        "t_rise_k",
        "t_max_voxel_c",
        "t_end_max_c",
        "t_max_c",
        "delta_t_max_k",
        "v_drop_v",
        "v_drop_hot_v",
        "r_dc_ohm",
        "r_hot_ohm",
        "p_joule_w",
        "total_power_w",
        "energy_err_rel",
        "kcl_err_rel",
    )
    recomputed_summary = {
        k: recomputed_res[k]
        for k in metric_keys
        if k in recomputed_res and recomputed_res[k] is not None
    }
    deltas: dict[str, float] = {}
    for k in metric_keys:
        if k in orig_summary and k in recomputed_summary:
            v0 = orig_summary[k]
            v1 = recomputed_summary[k]
            if _is_finite_real_mp(v0) and _is_finite_real_mp(v1):
                deltas[k] = float(v1) - float(v0)

    warnings = list(recomputed_env.get("warnings") or [])
    if not board_sha256_match and "board_sha256_mismatch" not in warnings:
        warnings.append("board_sha256_mismatch")
    if not matches_digest and "non_comparable_case" not in warnings:
        warnings.append("non_comparable_case")

    comparison = {
        "original_digest": orig_digest_raw,
        "recomputed_digest": new_digest,
        "matches_digest": bool(matches_digest),
        "board_sha256_match": bool(board_sha256_match),
        "board_sha256_matches": bool(board_sha256_match),
        "original": orig_summary,
        "recomputed": recomputed_summary,
        "deltas": deltas,
    }
    out = dict(recomputed_env)
    out["warnings"] = warnings
    out["result"] = {**recomputed_res, "warnings": warnings}
    out["comparison"] = comparison
    sealed = _seal_power_payload(out, surface=surface)
    _write_out_json(sealed, out_json, pretty=pretty)
    return sealed
