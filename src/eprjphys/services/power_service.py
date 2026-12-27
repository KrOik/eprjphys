"""Transport-agnostic power integrity, DC IR-drop, electro-thermal, PDN, and via services."""

import inspect
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.orchestration.board_cache import load_board_cached as load_board
from eprjphys.core.dc_precheck import screening_options
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.mcp.project_cache import Project
from eprjphys.server import build_info as build_info_mod
from eprjphys.server.board_studies import file_study
from eprjphys.services.board_service import run_probe, validate_output_path


def _call_supported(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` forwarding only keyword arguments accepted by its signature."""
    sig = inspect.signature(fn)
    accepts_varkw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_varkw:
        filtered = {k: v for k, v in kwargs.items() if v is not None or k in sig.parameters}
        return fn(*args, **filtered)
    allowed = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(*args, **filtered)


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
    has_thermal_overrides = any(
        x is not None
        for x in (convection, airflow_m_per_s, thermal_env, device_thermal_overrides)
    )
    if has_thermal_overrides:
        from eprjphys.orchestration.analysis import run_analyze_with_thermal_overrides

        return run_analyze_with_thermal_overrides(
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
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            stackup_preset=stackup_preset,
            top_n=top_n,
            out_json=out_json,
            pretty=pretty,
        )
    return _call_supported(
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
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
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
    return _call_supported(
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
    report = _call_supported(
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
        return _call_supported(report.to_dict, surface=surface)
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
    from eprjphys.server.http_bridge import (
        CachedBoardEntry,
        _preview_dc_via,
        _preview_return,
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
    result = _preview_dc_via(entry, clean_cfg) if dc else _preview_return(entry, clean_cfg)
    result.pop("board_token", None)
    return seal_structured_dict(
        result,
        build_watermark_payload(
            surface=surface,
            install_fp=get_telemetry_tracker().config.install_fp,
            build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
        ),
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
    from eprjphys.server.thermal_study import thermal_catalog

    board, intent = _thermal_board(board_path, intent_path)
    cat = thermal_catalog(board, intent=intent, source_path=board_path)
    payload = {
        "board_name": board.name,
        **cat,
    }
    return seal_structured_dict(
        payload,
        build_watermark_payload(
            surface=surface,
            install_fp=get_telemetry_tracker().config.install_fp,
            build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
        ),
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
    from eprjphys.orchestration.intent_io import resolve_rail_inputs
    from eprjphys.server.thermal_inputs import joule_inputs, thermal_options
    from eprjphys.server.thermal_study import (
        THERMAL_MESH_MAX_CELLS,
        _resolve_pinout_for_board,
        thermal_catalog,
        thermal_trial,
    )
    from eprjphys.solvers.mesh_25d import BoardDiscretization

    board, intent = _thermal_board(board_path, intent_path)
    pinout = _resolve_pinout_for_board(board, source_path=board_path)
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

    result = thermal_trial(board, trial_data, _get_grid, dc=dc, pinout=pinout)
    out: dict[str, Any] = {"board_name": board.name, **result}
    if not include_fields:
        out.pop("fields", None)
    return seal_structured_dict(
        out,
        build_watermark_payload(
            surface=surface,
            install_fp=get_telemetry_tracker().config.install_fp,
            build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
        ),
    )


__all__ = [
    "run_analyze",
    "run_field_preview",
    "run_power_crosstalk",
    "run_power_heatmap",
    "run_power_margins",
    "run_power_pdntarget",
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
