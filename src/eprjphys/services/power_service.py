"""Transport-agnostic power integrity, DC IR-drop, electro-thermal, PDN, and via services."""

import inspect
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.adapters import load_board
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


def run_power_thermal_catalog(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """List PCB components with resolved JEDEC 2R thermal specs, 5D status, and power estimates."""
    from eprjphys.server.thermal_study import thermal_catalog

    board = load_board(board_path)
    intent = load_power_intent(intent_path) if intent_path is not None else None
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
    """Run read-only 2.5D board thermal trial with JEDEC 2R junction models and derating curves."""
    from eprjphys.core.intent import pick_default_rail
    from eprjphys.server.thermal_study import (
        THERMAL_MESH_MAX_CELLS,
        _resolve_pinout_for_board,
        thermal_trial,
    )
    from eprjphys.solvers.mesh_25d import BoardDiscretization

    board = load_board(board_path)
    intent = load_power_intent(intent_path) if intent_path is not None else None
    trial_data = dict(data)
    if "airflow" not in trial_data and trial_data.get("airflow_m_per_s") is not None:
        trial_data["airflow"] = trial_data.pop("airflow_m_per_s")

    if intent is not None:
        if "ambient_temp_c" not in data:
            trial_data["ambient_temp_c"] = intent.ambient_temp_c
        if intent.thermal_env is not None:
            te = intent.thermal_env
            if "convection" not in data and te.convection in {
                "horizontal",
                "vertical",
                "forced",
                "constant",
            }:
                trial_data["convection"] = te.convection
            eff_mode = str(trial_data.get("convection") or "horizontal").strip().lower()
            same_or_inherited_mode = "convection" not in data or eff_mode == te.convection
            if eff_mode == "forced" and same_or_inherited_mode:
                if "airflow" not in trial_data and te.airflow_m_per_s is not None:
                    trial_data["airflow"] = te.airflow_m_per_s
                for key in ("airflow_side", "airflow_char_length_mm"):
                    if key not in data and getattr(te, key) is not None:
                        trial_data[key] = getattr(te, key)
            if eff_mode in {"forced", "constant"} and same_or_inherited_mode:
                for key in ("h_conv_top_w_per_m2k", "h_conv_bottom_w_per_m2k"):
                    if key not in data and getattr(te, key) is not None:
                        trial_data[key] = getattr(te, key)
            for key in (
                "radiation",
                "emissivity",
                "edge_cooling",
                "connector_cooling",
                "small_board_convection",
            ):
                if key not in data and getattr(te, key) is not None:
                    trial_data[key] = getattr(te, key)
            if (
                trial_data.get("connector_cooling") is True
                and "connector_conductance_w_per_k" not in data
                and te.connector_conductance_w_per_k
            ):
                trial_data["connector_conductance_w_per_k"] = dict(te.connector_conductance_w_per_k)
        if not trial_data.get("devices") and intent.devices:
            auto_devs: list[dict[str, Any]] = []
            for d in intent.devices:
                pw = d.dissipation_w if d.dissipation_w is not None else d.estimated_dissipation_w
                if pw is None or float(pw) <= 0.0:
                    continue
                item: dict[str, Any] = {"refdes": d.refdes, "dissipation_w": float(pw)}
                for opt_k in (
                    "package_family",
                    "layer",
                    "theta_ja_c_per_w",
                    "theta_jb_c_per_w",
                    "theta_jc_c_per_w",
                    "heatsink_rth_c_per_w",
                    "tj_max_c",
                ):
                    val = getattr(d, opt_k, None)
                    if val is not None:
                        item[opt_k] = val
                if d.footprint_size_mm is not None:
                    item["footprint_size_mm"] = list(d.footprint_size_mm)
                auto_devs.append(item)
            if auto_devs:
                trial_data["devices"] = auto_devs

    dc: dict[str, Any] | None = None
    if trial_data.get("joule") is True:
        eff_intent = intent or draft_power_intent_from_board(board)
        explicit_net = str(trial_data.get("net") or "").strip()
        if explicit_net:
            net = explicit_net
            rail = eff_intent.get_rail(net)
            pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net) if p.refdes))
            sources = list(
                trial_data.get("source_refs")
                or (rail.source_refs if rail and rail.source_refs else None)
                or (pad_refs[:1] if pad_refs else [])
            )
            sinks = list(
                trial_data.get("sink_refs")
                or (rail.load_refs if rail and rail.load_refs else None)
                or [r for r in pad_refs if r not in sources]
            )
            v_src = float(
                trial_data.get("voltage_v")
                or (rail.nominal_voltage_v if rail and rail.nominal_voltage_v else None)
                or 3.3
            )
            i_tot = float(
                trial_data.get("current_a")
                or (rail.max_current_a if rail and rail.max_current_a else None)
                or 1.0
            )
        else:
            def_net, def_srcs, def_snks, def_v, def_i = pick_default_rail(board, eff_intent)
            net = def_net
            rail = eff_intent.get_rail(net)
            sources = list(
                trial_data.get("source_refs") or (rail.source_refs if rail else None) or def_srcs
            )
            sinks = list(
                trial_data.get("sink_refs") or (rail.load_refs if rail else None) or def_snks
            )
            v_src = float(
                trial_data.get("voltage_v")
                or (rail.nominal_voltage_v if rail and rail.nominal_voltage_v else None)
                or def_v
            )
            i_tot = float(
                trial_data.get("current_a")
                or (rail.max_current_a if rail and rail.max_current_a else None)
                or def_i
            )
        sc = trial_data.get("sink_currents") or (
            rail.sink_currents if rail and rail.sink_currents else None
        )
        sw = trial_data.get("sink_weights") or (
            rail.sink_weights if rail and rail.sink_weights else None
        )
        dc = {
            "net": net,
            "source_refs": sources,
            "sink_refs": sinks,
            "v_source": v_src,
            "total_current_a": i_tot,
            "sink_currents": sc,
            "sink_weights": sw,
        }

    mesh_cap = THERMAL_MESH_MAX_CELLS if trial_data.get("mesh_check") and dc is None else 500_000

    def _get_grid(pitch: float):
        return BoardDiscretization(board, pitch, max_grid_cells=mesh_cap)

    pinout = _resolve_pinout_for_board(board, source_path=board_path)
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
