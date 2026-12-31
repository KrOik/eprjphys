"""Transport-agnostic signal integrity, impedance, return-path, crosstalk, and GND noise."""

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.core.payload import dumps_canonical, normalize_path_str
from eprjphys.orchestration.board_studies import file_study
from eprjphys.services.pipeline_dispatch import call_supported
from eprjphys.services.power_service import run_field_preview
from eprjphys.server import build_info as build_info_mod
from eprjphys.solvers.foil_ac_2d import (
    board_trace_ac_study,
    board_trace_ac_thermal_study,
)
from eprjphys.solvers.ibis_static import (
    solve_board_ibis_boundary,
    solve_ibis_dc_operating_point,
)
from eprjphys.solvers.ibis_transient import (
    solve_board_ibis_prbs_eye,
    solve_board_ibis_transient,
)


def run_signal_coverage(
    board_path: Path,
    *,
    scope: str | None = None,
    nets: Sequence[str] | None = None,
    ground_nets: Sequence[str] | None = None,
    pixel_mm: float | None = None,
    target_distance_mm: float | None = None,
    ground_mm: float | None = None,
    power_mm: float | None = None,
    f_max_mhz: float | None = None,
    rise_time_ns: float | None = None,
    include_fields: bool | None = None,
    out_json: Path | None = None,
    out_html: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Compute geodesic return-path and ground-pour stitching coverage across a PCB."""
    options: dict[str, Any] = {}
    if scope is not None:
        options["scope"] = scope
    if nets is not None:
        options["nets"] = list(nets)
    if ground_nets is not None:
        options["ground_nets"] = list(ground_nets)
    if pixel_mm is not None:
        options["pixel_mm"] = float(pixel_mm)
    if target_distance_mm is not None:
        options["target_distance_mm"] = float(target_distance_mm)
    if ground_mm is not None:
        options["ground_mm"] = float(ground_mm)
    if power_mm is not None:
        options["power_mm"] = float(power_mm)
    if f_max_mhz is not None:
        options["f_max_mhz"] = float(f_max_mhz)
    if rise_time_ns is not None:
        options["rise_time_ns"] = float(rise_time_ns)
    if include_fields is not None:
        options["include_fields"] = bool(include_fields)
    if out_json is not None:
        options["out_json"] = out_json
    if out_html is not None:
        options["out_html"] = out_html
    if pretty:
        options["pretty"] = pretty

    return pipeline.run_signal_coverage(board_path, surface=surface, **options)


def _run_signal_study(
    action: str,
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    merged_cfg = dict(config or {})
    if nets is not None:
        merged_cfg["nets"] = list(nets)
    return file_study(
        board_path,
        action=action,
        config=merged_cfg,
        intent_path=intent_path,
        surface=surface,
    )


def run_signal_fabband(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Compare fabrication impedance tolerances and cross-section 2D fields."""
    return _run_signal_study(
        "fabband",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


def run_signal_waveform(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Analyze routed high-speed channels, synthetic TDR profiles, and PRBS7 eye openings."""
    return _run_signal_study(
        "waveform",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


def run_signal_xtalk(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Scan edge-coupled and broadside NEXT/FEXT crosstalk across routed nets."""
    return _run_signal_study(
        "xtalk",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


def run_signal_exposure(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Rank EMI/crosstalk interference exposure around clock, switching, and source nets."""
    return _run_signal_study(
        "exposure",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


def run_signal_tradeoff(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Batch-compare candidate differential trace width/gap cross-sections against target Zdiff."""
    return _run_signal_study(
        "tradeoff",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


def run_signal_netlist(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Export Touchstone S-parameters and passive SPICE netlists as a ZIP archive."""
    return _run_signal_study(
        "netlist",
        board_path,
        intent_path=intent_path,
        nets=nets,
        config=config,
        surface=surface,
    )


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
    include_soldermask: bool = True,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run standalone JLCPCB Impedance Calculator (forward Z0/Zdiff or inverse width synthesis)."""
    return call_supported(
        pipeline.run_jlc_impedance_calc,
        width_mm=width_mm,
        target_ohm=target_ohm,
        differential=differential,
        spacing_mm=spacing_mm,
        coplanar_gap_mm=coplanar_gap_mm,
        preset_id=preset_id,
        signal_layer=signal_layer,
        topology=topology,
        include_soldermask=include_soldermask,
        out_json=out_json,
        pretty=pretty,
    )


def run_impedance(
    board_path: Path,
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
    """Run quasi-static single-ended & differential-pair impedance scan on a board."""
    if not math.isfinite(default_er) or default_er <= 0.0:
        raise ValueError(f"default_er must be a finite positive number, got {default_er!r}.")
    if not math.isfinite(se_target_ohm) or se_target_ohm <= 0.0:
        raise ValueError(
            f"se_target_ohm must be a finite positive number, got {se_target_ohm!r}."
        )
    if not math.isfinite(tolerance_pct) or tolerance_pct <= 0.0:
        raise ValueError(
            f"tolerance_pct must be a finite positive number, got {tolerance_pct!r}."
        )
    if not math.isfinite(max_skew_ps) or max_skew_ps < 0.0:
        raise ValueError(f"max_skew_ps must be finite and >= 0, got {max_skew_ps!r}.")
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n!r}.")

    net_list = list(nets) if nets is not None else None
    res = call_supported(
        pipeline.run_impedance_scan,
        board_path,
        nets=net_list,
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
        out_json=out_json,
        pretty=pretty,
    )
    return res.to_compact_dict(top_n=top_n) if hasattr(res, "to_compact_dict") else dict(res)


def run_signal_impedance(
    board_path: Path | None = None,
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
    calc_width_mm: float | None = None,
    solve_width: bool = False,
    differential: bool = False,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    signal_layer: int = 1,
    topology: str | None = None,
) -> dict[str, Any]:
    """Dispatch standalone JLCPCB impedance calculator or full-board impedance & skew scan."""
    if calc_width_mm is not None or solve_width:
        out = run_jlc_impedance_calc(
            width_mm=float(calc_width_mm) if calc_width_mm is not None else None,
            target_ohm=float(se_target_ohm) if solve_width else None,
            differential=bool(differential),
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=stackup_preset,
            signal_layer=int(signal_layer),
            topology=topology,
            include_soldermask=bool(include_soldermask),
        )
        return {"ok": True, **out}

    if board_path is None:
        raise ValueError(
            "board_path (or board_ref / board_token) is required unless calc_width_mm or "
            "solve_width is set."
        )
    out = run_impedance(
        board_path,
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
    return {"ok": True, **out}


def run_signal_loopstudy(
    board_path: Path,
    *,
    config: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Preview ground return loop, transfer impedance, or joint DC/AC/PDN trials."""
    return run_field_preview(
        board_path,
        dc=False,
        config=config,
        surface=surface,
        intent_path=intent_path,
    )


def run_gnd_noise(
    board_path: Path,
    *,
    identify_only: bool = False,
    config: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "cli",
) -> dict[str, Any]:
    """Run 2.5D copper GND return-current, plane-resonance, and noise coupling scan."""
    if out_json is not None and out_json.resolve() == board_path.resolve():
        raise ValueError("Choose an output distinct from the board")
    cfg_map = dict(config) if config is not None else {}

    if identify_only:
        out = pipeline.identify_board_gnd_noise(
            board_path,
            gnd_net=cfg_map.get("gnd_net"),
            intent_path=intent_path,
            surface=surface,
        )
        if out_json is not None:
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(
                dumps_canonical(out, pretty=pretty) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            out["out_json"] = normalize_path_str(out_json)
        return out

    return pipeline.run_gnd_noise_scan(
        board_path,
        surface=surface,
        config=cfg_map,
        intent_path=intent_path,
        out_json=out_json,
        pretty=pretty,
    )


run_signal_gndnoise = run_gnd_noise


__all__ = [
    "run_gnd_noise",
    "run_impedance",
    "run_jlc_impedance_calc",
    "run_signal_coverage",
    "run_signal_exposure",
    "run_signal_fabband",
    "run_signal_gndnoise",
    "run_signal_impedance",
    "run_signal_loopstudy",
    "run_signal_netlist",
    "run_signal_tradeoff",
    "run_signal_waveform",
    "run_signal_xtalk",
]


def run_signal_foil_ac_on_board(
    board: Any,
    *,
    net: str,
    frequency_hz: float = 1e7,
    current_rms_a: float = 1.0,
    temp_c: float = 25.0,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    include_nearby_conductors: bool = True,
    include_fields: bool = False,
    include_convergence: bool = False,
    coupled_thermal: bool = False,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run 2D MQS eddy-current AC copper loss & proximity study on an already-loaded board."""
    result = board_trace_ac_study(
        board,
        net,
        frequency_hz=float(frequency_hz),
        current_rms_a=float(current_rms_a),
        temp_c=float(temp_c),
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        include_nearby_conductors=bool(include_nearby_conductors),
        include_fields=bool(include_fields),
        include_convergence=bool(include_convergence),
    )
    if coupled_thermal:
        result["electrothermal"] = board_trace_ac_thermal_study(
            board,
            net,
            frequency_hz=float(frequency_hz),
            current_rms_a=float(current_rms_a),
            ambient_c=float(ambient_c),
            h_top_w_m2k=float(h_top_w_m2k),
            h_bot_w_m2k=float(h_bot_w_m2k),
            roughness_model=roughness_model,
            roughness=roughness,
            rq_um=rq_um,
            include_thermal_field=True,
        )
    payload: dict[str, Any] = {
        "ok": True,
        "board_name": getattr(board, "name", ""),
        "foil_ac_2d": result,
    }
    return seal_structured_dict(
        payload,
        build_watermark_payload(
            surface=surface,
            build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
        ),
    )


def run_signal_foil_ac(
    board_path: Path,
    *,
    net: str,
    frequency_hz: float = 1e7,
    current_rms_a: float = 1.0,
    temp_c: float = 25.0,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    include_nearby_conductors: bool = True,
    include_fields: bool = False,
    include_convergence: bool = False,
    coupled_thermal: bool = False,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Run 2D MQS eddy-current AC copper loss & proximity study on a PCB file."""
    board = load_board(board_path)
    out = run_signal_foil_ac_on_board(
        board,
        net=net,
        frequency_hz=frequency_hz,
        current_rms_a=current_rms_a,
        temp_c=temp_c,
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        include_nearby_conductors=include_nearby_conductors,
        include_fields=include_fields,
        include_convergence=include_convergence,
        coupled_thermal=coupled_thermal,
        ambient_c=ambient_c,
        h_top_w_m2k=h_top_w_m2k,
        h_bot_w_m2k=h_bot_w_m2k,
        surface=surface,
    )
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(out, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        out["out_json"] = normalize_path_str(out_json)
    return out


def _resolve_ibis_text(*, ibis_path: Path | str | None, ibis_text: str | None) -> str:
    if isinstance(ibis_text, str) and ibis_text.strip():
        return ibis_text
    if ibis_path is not None:
        path = Path(ibis_path)
        if not path.is_file():
            raise FileNotFoundError(f"IBIS file not found: {path}")
        return path.read_text(encoding="utf-8", errors="replace")
    raise ValueError("Provide ibis_path or ibis_text.")


def run_signal_ibis_boundary_on_board(
    board: Any | None,
    *,
    net: str | None = None,
    ibis_path: Path | str | None = None,
    ibis_text: str | None = None,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    receiver_ibis_path: Path | str | None = None,
    receiver_ibis_text: str | None = None,
    receiver_model_name: str | None = None,
    corners: Sequence[str] = ("min", "typ", "max"),
    corner: str | None = None,
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    frequency_hz: float = 1e8,
    rx_ohm: float | None = None,
    include_package: bool = True,
    temp_c: float = 20.0,
    vih_v: float | None = None,
    vil_v: float | None = None,
    include_transient: bool = False,
    include_prbs_eye: bool = False,
    bit_rate_gbps: float = 1.0,
    edge: str = "rising",
    line_model: str = "bergeron",
    series_r_ohm: float = 0.0,
    time_step_check: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Solve non-linear IBIS DC load-line operating point and AC channel boundary."""
    drv_text = _resolve_ibis_text(ibis_path=ibis_path, ibis_text=ibis_text)
    rx_text: str | None = None
    if (isinstance(receiver_ibis_text, str) and receiver_ibis_text.strip()) or (
        receiver_ibis_path is not None
    ):
        rx_text = _resolve_ibis_text(
            ibis_path=receiver_ibis_path, ibis_text=receiver_ibis_text
        )

    if board is None:
        eff_corner = corner or (corners[0] if corners else "typ")
        res = solve_ibis_dc_operating_point(
            drv_text,
            corner=eff_corner,  # type: ignore[arg-type]
            load_ohm=float(load_ohm),
            load_v=float(load_v),
            receiver_clamp_model=rx_text,
            model_name=model_name,
            receiver_model_name=receiver_model_name,
            vih_v=vih_v,
            vil_v=vil_v,
        )
        return seal_structured_dict(
            {"ok": True, "mode": "ibis_dc_operating_point", **res},
            build_watermark_payload(
                surface=surface,
                build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
            ),
        )

    if not net or not net.strip():
        raise ValueError("net is required when coupling IBIS boundary with a PCB.")
    eff_corners = tuple(corners) if corners else ("min", "typ", "max")
    res = solve_board_ibis_boundary(
        board,
        net.strip(),
        drv_text,
        model_name=model_name,
        component_name=component_name,
        pin_name=pin_name,
        receiver_model=rx_text,
        receiver_model_name=receiver_model_name,
        corners=eff_corners,  # type: ignore[arg-type]
        load_ohm=float(load_ohm),
        load_v=float(load_v),
        frequency_hz=float(frequency_hz),
        rx_ohm=rx_ohm,
        include_package=bool(include_package),
        temp_c=float(temp_c),
        vih_v=vih_v,
        vil_v=vil_v,
    )
    payload: dict[str, Any] = {
        "ok": True,
        "board_name": getattr(board, "name", ""),
        "mode": "ibis_boundary",
        **res,
    }
    if include_transient:
        eff_corner = corner or (eff_corners[0] if eff_corners else "typ")
        payload["transient"] = solve_board_ibis_transient(
            board,
            net.strip(),
            drv_text,
            model_name=model_name,
            component_name=component_name,
            pin_name=pin_name,
            receiver_model=rx_text,
            receiver_model_name=receiver_model_name,
            edge=edge,  # type: ignore[arg-type]
            corner=eff_corner,  # type: ignore[arg-type]
            line_model=line_model,  # type: ignore[arg-type]
            series_r_ohm=float(series_r_ohm),
            load_ohm=float(load_ohm),
            load_v=float(load_v),
            include_package=bool(include_package),
            temp_c=float(temp_c),
            time_step_check=bool(time_step_check),
        )
    if include_prbs_eye:
        eff_corner = corner or (eff_corners[0] if eff_corners else "typ")
        payload["prbs_eye"] = solve_board_ibis_prbs_eye(
            board,
            net.strip(),
            drv_text,
            bit_rate_gbps=float(bit_rate_gbps),
            model_name=model_name,
            component_name=component_name,
            pin_name=pin_name,
            receiver_model=rx_text,
            receiver_model_name=receiver_model_name,
            corner=eff_corner,  # type: ignore[arg-type]
            line_model=line_model,  # type: ignore[arg-type]
            series_r_ohm=float(series_r_ohm),
            load_ohm=float(load_ohm),
            load_v=float(load_v),
            include_package=bool(include_package),
            temp_c=float(temp_c),
        )
    return seal_structured_dict(
        payload,
        build_watermark_payload(
            surface=surface,
            build_stamp=build_info_mod.get_build_info().get("build_stamp", ""),
        ),
    )


def run_signal_ibis_boundary(
    board_path: Path | None = None,
    *,
    net: str | None = None,
    ibis_path: Path | str | None = None,
    ibis_text: str | None = None,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    receiver_ibis_path: Path | str | None = None,
    receiver_ibis_text: str | None = None,
    receiver_model_name: str | None = None,
    corners: Sequence[str] = ("min", "typ", "max"),
    corner: str | None = None,
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    frequency_hz: float = 1e8,
    rx_ohm: float | None = None,
    include_package: bool = True,
    temp_c: float = 20.0,
    vih_v: float | None = None,
    vil_v: float | None = None,
    include_transient: bool = False,
    edge: str = "rising",
    line_model: str = "bergeron",
    series_r_ohm: float = 0.0,
    time_step_check: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Solve IBIS DC load-line operating point and PCB channel boundary from disk."""
    board = load_board(board_path) if board_path is not None else None
    out = run_signal_ibis_boundary_on_board(
        board,
        net=net,
        ibis_path=ibis_path,
        ibis_text=ibis_text,
        model_name=model_name,
        component_name=component_name,
        pin_name=pin_name,
        receiver_ibis_path=receiver_ibis_path,
        receiver_ibis_text=receiver_ibis_text,
        receiver_model_name=receiver_model_name,
        corners=corners,
        corner=corner,
        load_ohm=load_ohm,
        load_v=load_v,
        frequency_hz=frequency_hz,
        rx_ohm=rx_ohm,
        include_package=include_package,
        temp_c=temp_c,
        vih_v=vih_v,
        vil_v=vil_v,
        include_transient=include_transient,
        edge=edge,
        line_model=line_model,
        series_r_ohm=series_r_ohm,
        time_step_check=time_step_check,
        surface=surface,
    )
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(out, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        out["out_json"] = normalize_path_str(out_json)
    return out


def run_signal_diff_mode_on_board(
    board: Any,
    *,
    pos_net: str,
    neg_net: str,
    f_min_hz: float = 1.0e8,
    f_max_hz: float = 1.0e10,
    n_points: int = 100,
    s_cd21_limit_db: float = -20.0,
    f_nyquist_hz: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level 4-port differential-pair mixed-mode conversion (S_cd21/S_dc21)."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.diff_mode_conversion import board_diff_pair_mode_conversion

    res = board_diff_pair_mode_conversion(
        board,
        pos_net,
        neg_net,
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
        s_cd21_limit_db=s_cd21_limit_db,
        f_nyquist_hz=f_nyquist_hz,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_emi_radiated_on_board(
    board: Any,
    *,
    pos_net: str,
    neg_net: str,
    diff_voltage_v: float = 0.4,
    z_diff_ohm: float = 100.0,
    cable_length_mm: float = 150.0,
    loop_area_mm2: float = 20.0,
    standard: str = "cispr32_class_b_3m",
    f_min_hz: float = 30.0e6,
    f_max_hz: float = 1.0e9,
    n_points: int = 80,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run board-level differential-pair far-field radiated EMI screening."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.emi_radiated import board_emi_radiated_screening

    res = board_emi_radiated_screening(
        board,
        pos_net=pos_net,
        neg_net=neg_net,
        diff_voltage_v=diff_voltage_v,
        z_diff_ohm=z_diff_ohm,
        cable_length_mm=cable_length_mm,
        loop_area_mm2=loop_area_mm2,
        standard=standard,  # type: ignore[arg-type]
        f_min_hz=f_min_hz,
        f_max_hz=f_max_hz,
        n_points=n_points,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_equalization(
    *,
    length_mm: float = 150.0,
    bit_rate_hz: float = 16.0e9,
    temps_c: Sequence[float] = (25.0, 85.0, 105.0),
    z0_ohm: float = 50.0,
    er: float = 4.2,
    eps_eff: float = 3.3,
    tan_delta: float = 0.018,
    roughness: str = "hvlp",
    dfe_taps: int = 1,
    dfe_limit_v: float = 0.12,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate thermal-corner SerDes equalization (FFE/CTLE/DFE) PDA eye margins."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.si_equalization import DfeSpec, evaluate_thermal_equalization_corners
    from eprjphys.solvers.si_line_rlgc import LineSpec

    line = LineSpec(
        length_mm=length_mm,
        z0_ohm=z0_ohm,
        eps_eff=eps_eff,
        er=er,
        tan_delta=tan_delta,
        roughness=roughness,
    )
    dfe = DfeSpec(n_taps=dfe_taps, tap_limits_v=(dfe_limit_v,)) if dfe_taps > 0 else None
    res = evaluate_thermal_equalization_corners(
        line,
        bit_rate_hz=bit_rate_hz,
        temps_c=temps_c,
        dfe=dfe,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_vector_fit(
    *,
    f_hz: Sequence[float],
    response_re: Sequence[float],
    response_im: Sequence[float],
    n_poles: int = 8,
    domain: str = "s",
    extract_delay: bool = True,
    subckt_name: str = "EPRJPHYS_VF",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Fit a causal rational macromodel via real-valued RVF (optionally delay-extracted)."""
    import numpy as np

    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.vector_fitting import (
        export_vector_fit_spice,
        fit_delayed_vector_model,
        fit_vector_model,
    )

    if len(f_hz) != len(response_re) or len(f_hz) != len(response_im):
        raise ValueError("f_hz, response_re, and response_im must have equal length")
    y = np.asarray(response_re, dtype=float) + 1j * np.asarray(response_im, dtype=float)
    if extract_delay:
        dmodel = fit_delayed_vector_model(
            f_hz, y, n_poles=n_poles, domain=domain  # type: ignore[arg-type]
        )
        base = dmodel.base_model
        delay_s = float(dmodel.delay_s)
        rel_rmse = float(dmodel.rel_rmse)
        max_abs = float(dmodel.max_abs_err)
    else:
        base = fit_vector_model(
            f_hz, y, n_poles=n_poles, domain=domain  # type: ignore[arg-type]
        )
        delay_s = 0.0
        rel_rmse = float(base.rel_rmse)
        max_abs = float(base.max_abs_err)

    out: dict[str, Any] = {
        "ok": True,
        "delay_s": delay_s,
        "poles_re": base.poles.real.tolist(),
        "poles_im": base.poles.imag.tolist(),
        "residues_re": base.residues.real.tolist(),
        "residues_im": base.residues.imag.tolist(),
        "d": float(base.d),
        "e": float(base.e),
        "rel_rmse": rel_rmse,
        "max_abs_err": max_abs,
        "all_poles_stable": bool(base.all_poles_stable),
        "passivity_ok": bool(base.passivity_ok),
        "spice": export_vector_fit_spice(base, subckt_name=subckt_name),
        "provenance": base.provenance(),
    }
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_impedance_yield(
    *,
    topology: str,
    target_ohm: float,
    tolerance_pct: float = 10.0,
    w_mm: float = 0.2,
    h_mm: float = 0.1,
    t_mm: float = 0.035,
    er: float = 4.2,
    s_mm: float = 0.15,
    w_tol_mm: float = 0.015,
    h_tol_pct: float = 10.0,
    t_tol_pct: float = 10.0,
    er_tol_pct: float = 4.0,
    s_tol_mm: float = 0.015,
    n_samples: int = 2000,
    seed: int = 42,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run Monte-Carlo controlled-impedance fabrication tolerance yield & sensitivity study."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.impedance_yield import ImpedanceFabSpec, evaluate_impedance_yield

    spec = ImpedanceFabSpec(
        topology=topology,  # type: ignore[arg-type]
        target_ohm=target_ohm,
        tolerance_pct=tolerance_pct,
        w_mm=w_mm,
        h_mm=h_mm,
        t_mm=t_mm,
        er=er,
        s_mm=s_mm,
        w_tol_mm=w_tol_mm,
        h_tol_pct=h_tol_pct,
        t_tol_pct=t_tol_pct,
        er_tol_pct=er_tol_pct,
        s_tol_mm=s_tol_mm,
    )
    res = evaluate_impedance_yield(spec, n_samples=n_samples, seed=seed)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_diff_via_pair(
    *,
    pitch_mm: float = 0.80,
    drill_mm: float = 0.25,
    pad_mm: float = 0.45,
    antipad_mm: float = 0.90,
    active_length_mm: float = 0.80,
    stub_length_mm: float = 0.60,
    er: float = 4.0,
    tan_delta: float = 0.015,
    n_planes: int = 4,
    n_gnd_stitch_vias: int = 2,
    gnd_stitch_radius_mm: float = 1.0,
    z_diff_ref_ohm: float = 100.0,
    f_nyquist_hz: float = 14.0e9,
    optimize_antipad: bool = True,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate coupled differential via-pair S-parameters and optional antipad optimization."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.differential_via_pair import (
        DiffViaPairSpec,
        evaluate_diff_via_sparams,
        optimize_diff_via_antipad,
    )

    spec = DiffViaPairSpec(
        pitch_mm=pitch_mm,
        drill_mm=drill_mm,
        pad_mm=pad_mm,
        antipad_mm=antipad_mm,
        active_length_mm=active_length_mm,
        stub_length_mm=stub_length_mm,
        er=er,
        tan_delta=tan_delta,
        n_planes=n_planes,
        n_gnd_stitch_vias=n_gnd_stitch_vias,
        gnd_stitch_radius_mm=gnd_stitch_radius_mm,
        z_diff_ref_ohm=z_diff_ref_ohm,
    )
    res = evaluate_diff_via_sparams(spec, f_nyquist_hz=f_nyquist_hz)
    out: dict[str, Any] = {"ok": True, **res}
    if optimize_antipad:
        out["antipad_optimization"] = optimize_diff_via_antipad(spec, f_nyquist_hz=f_nyquist_hz)
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_esd_tvs_clamp(
    *,
    v_charge_kv: float = 8.0,
    tvs_v_br_v: float = 5.5,
    tvs_r_dyn_ohm: float = 0.25,
    tvs_l_stub_nh: float = 1.5,
    r_series_ohm: float = 10.0,
    l_series_nh: float = 2.0,
    ic_v_clamp_v: float = 7.0,
    ic_r_dyn_ohm: float = 1.5,
    ic_c_pin_pf: float = 5.0,
    ic_max_peak_v: float = 18.0,
    ic_max_peak_a: float = 3.5,
    duration_ns: float = 100.0,
    dt_ns: float = 0.1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate IEC 61000-4-2 contact ESD surge & TVS/IC nonlinear clamping transient."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.esd_tvs_clamp import EsdClampNetworkSpec, simulate_esd_tvs_clamp

    spec = EsdClampNetworkSpec(
        v_charge_kv=v_charge_kv,
        tvs_v_br_v=tvs_v_br_v,
        tvs_r_dyn_ohm=tvs_r_dyn_ohm,
        tvs_l_stub_nh=tvs_l_stub_nh,
        r_series_ohm=r_series_ohm,
        l_series_nh=l_series_nh,
        ic_v_clamp_v=ic_v_clamp_v,
        ic_r_dyn_ohm=ic_r_dyn_ohm,
        ic_c_pin_pf=ic_c_pin_pf,
        ic_max_peak_v=ic_max_peak_v,
        ic_max_peak_a=ic_max_peak_a,
    )
    res = simulate_esd_tvs_clamp(spec, duration_ns=duration_ns, dt_ns=dt_ns)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_ibis_multidrop(
    *,
    ibis_text: str,
    topology: str = "tbranch",
    model_name: str | None = None,
    edge: str = "rising",
    corner: str = "typ",
    series_r_ohm: float = 0.0,
    trunk: Mapping[str, Any] | None = None,
    branches: Sequence[Mapping[str, Any]] | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
    drops: Sequence[Mapping[str, Any]] | None = None,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run nonlinear IBIS multi-drop T-branch or fly-by transient Bergeron simulation."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ibis_multidrop import (
        DropReceiver,
        TLineBranch,
        solve_ibis_flyby_transient,
        solve_ibis_tbranch_transient,
    )

    if not isinstance(ibis_text, str) or not ibis_text.strip():
        raise ValueError("ibis_text must be a non-empty IBIS model string")
    topo = str(topology or "tbranch").strip().lower()
    if topo == "tbranch":
        trk_raw = dict(trunk or {})
        trunk_obj = TLineBranch(
            name=str(trk_raw.get("name", "trunk")),
            z0_ohm=float(trk_raw.get("z0_ohm", 50.0)),
            delay_s=float(trk_raw.get("delay_s", 0.25e-9)),
        )
        if not branches:
            raise ValueError("branches must be a non-empty list for topology='tbranch'")
        br_pairs = []
        for idx, item in enumerate(branches):
            b_obj = TLineBranch(
                name=str(item.get("name", f"br{idx + 1}")),
                z0_ohm=float(item.get("z0_ohm", 50.0)),
                delay_s=float(item.get("delay_s", 0.20e-9)),
            )
            rx_obj = DropReceiver(
                name=str(item.get("rx_name", f"RX{idx + 1}")),
                r_term_ohm=float(item.get("r_term_ohm", 1.0e6)),
                v_term_v=float(item.get("v_term_v", 0.0)),
                c_load_pf=float(item.get("c_load_pf", 2.0)),
            )
            br_pairs.append((b_obj, rx_obj))
        res = solve_ibis_tbranch_transient(
            ibis_text,
            trunk=trunk_obj,
            branches=br_pairs,
            edge=edge,  # type: ignore[arg-type]
            corner=corner,  # type: ignore[arg-type]
            series_r_ohm=float(series_r_ohm),
            dt_s=float(dt_s) if dt_s is not None else None,
            t_stop_s=float(t_stop_s) if t_stop_s is not None else None,
            model_name=model_name,
        )
    elif topo == "flyby":
        if not segments or not drops or len(segments) != len(drops):
            raise ValueError("segments and drops must be non-empty lists of equal length")
        seg_objs = [
            TLineBranch(
                name=str(s.get("name", f"seg{idx + 1}")),
                z0_ohm=float(s.get("z0_ohm", 50.0)),
                delay_s=float(s.get("delay_s", 0.20e-9)),
            )
            for idx, s in enumerate(segments)
        ]
        drop_objs = [
            DropReceiver(
                name=str(d.get("name", f"RX{idx + 1}")),
                r_term_ohm=float(d.get("r_term_ohm", 1.0e6)),
                v_term_v=float(d.get("v_term_v", 0.0)),
                c_load_pf=float(d.get("c_load_pf", 2.0)),
            )
            for idx, d in enumerate(drops)
        ]
        res = solve_ibis_flyby_transient(
            ibis_text,
            segments=seg_objs,
            drops=drop_objs,
            edge=edge,  # type: ignore[arg-type]
            corner=corner,  # type: ignore[arg-type]
            series_r_ohm=float(series_r_ohm),
            dt_s=float(dt_s) if dt_s is not None else None,
            t_stop_s=float(t_stop_s) if t_stop_s is not None else None,
            model_name=model_name,
        )
    else:
        raise ValueError("topology must be 'tbranch' or 'flyby'")

    out: dict[str, Any] = {"ok": True, "topology": topo, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_mtl_crosstalk(
    *,
    f_start_ghz: float = 0.1,
    f_stop_ghz: float = 5.0,
    n_points: int = 25,
    length_m: float = 0.05,
    n_lines: int = 4,
    width_mm: float = 0.15,
    spacing_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er: float = 4.3,
    tan_d: float = 0.02,
    z0_ohm: float = 50.0,
    victim_index: int = 0,
    freqs_ghz: Sequence[float] | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Sweep coupled N-conductor microstrip bus crosstalk over frequency."""
    import numpy as np

    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.mtl_coupled_bus import sweep_coupled_bus_crosstalk

    if freqs_ghz is not None:
        f_hz = [float(f) * 1.0e9 for f in freqs_ghz]
    else:
        if n_points < 2 or n_points > 500:
            raise ValueError("n_points must be in 2..500")
        if f_stop_ghz <= f_start_ghz or f_start_ghz < 0.0:
            raise ValueError("Require 0 <= f_start_ghz < f_stop_ghz")
        f_hz = np.linspace(float(f_start_ghz) * 1e9, float(f_stop_ghz) * 1e9, int(n_points))
    res = sweep_coupled_bus_crosstalk(
        f_hz,
        length_m=float(length_m),
        n_lines=int(n_lines),
        width_mm=float(width_mm),
        spacing_mm=float(spacing_mm),
        height_mm=float(height_mm),
        thickness_mm=float(thickness_mm),
        er=float(er),
        tan_d=float(tan_d),
        z0_ohm=float(z0_ohm),
        victim_index=int(victim_index),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_ibis_ssn(
    *,
    ibis_text: str,
    n_aggressors: int = 4,
    edge: str = "falling",
    victim_state: str = "low",
    corner: str = "typ",
    r_vdd_ohm: float = 0.05,
    l_vdd_nh: float = 1.5,
    r_gnd_ohm: float = 0.05,
    l_gnd_nh: float = 1.5,
    c_pkg_nf: float = 0.2,
    r_load_ohm: float = 50.0,
    v_term_v: float = 0.0,
    c_load_pf: float = 5.0,
    dt_s: float | None = None,
    t_stop_s: float | None = None,
    model_name: str | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run power-aware IBIS Simultaneous Switching Noise (SSN) & rail-bounce simulation."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ibis_ssn_bounce import simulate_ibis_ssn_bounce

    if not isinstance(ibis_text, str) or not ibis_text.strip():
        raise ValueError("ibis_text must be a non-empty IBIS model string")
    res = simulate_ibis_ssn_bounce(
        ibis_text,
        n_aggressors=int(n_aggressors),
        edge=edge,  # type: ignore[arg-type]
        victim_state=victim_state,  # type: ignore[arg-type]
        corner=corner,  # type: ignore[arg-type]
        r_vdd_ohm=float(r_vdd_ohm),
        l_vdd_nh=float(l_vdd_nh),
        r_gnd_ohm=float(r_gnd_ohm),
        l_gnd_nh=float(l_gnd_nh),
        c_pkg_nf=float(c_pkg_nf),
        r_load_ohm=float(r_load_ohm),
        v_term_v=float(v_term_v),
        c_load_pf=float(c_load_pf),
        dt_s=float(dt_s) if dt_s is not None else None,
        t_stop_s=float(t_stop_s) if t_stop_s is not None else None,
        model_name=model_name,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_return_via_spacing(
    *,
    board: Any = None,
    net: str | None = None,
    f_max_ghz: float = 5.0,
    er: float = 4.3,
    via_height_mm: float = 1.6,
    via_drill_mm: float = 0.30,
    stitch_distance_mm: float = 1.5,
    n_stitch_vias: int = 1,
    z0_ohm: float = 50.0,
    guard_divisor: float = 10.0,
    gnd_net: str | None = None,
    max_stitch_dist_mm: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate stitch-via spacing rule or run real-board signal-via return audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.return_via_spacing import (
        board_return_via_spacing_audit,
        evaluate_stitch_via_spacing,
    )

    if board is not None and net:
        res = board_return_via_spacing_audit(
            board,
            net=str(net),
            f_max_ghz=float(f_max_ghz),
            gnd_net=gnd_net,
            max_stitch_dist_mm=max_stitch_dist_mm,
            er=float(er),
        )
    else:
        res = evaluate_stitch_via_spacing(
            f_max_ghz=float(f_max_ghz),
            er=float(er),
            via_height_mm=float(via_height_mm),
            via_drill_mm=float(via_drill_mm),
            stitch_distance_mm=float(stitch_distance_mm),
            n_stitch_vias=int(n_stitch_vias),
            z0_ohm=float(z0_ohm),
            guard_divisor=float(guard_divisor),
        )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_serpentine_delay(
    *,
    n_legs: int = 4,
    leg_length_mm: float = 10.0,
    width_mm: float = 0.15,
    spacing_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er: float = 4.3,
    tan_d: float = 0.02,
    z0_ohm: float = 50.0,
    freqs_ghz: Sequence[float] | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Sweep a folded parallel-leg serpentine meander and measure delay speed-up."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.serpentine_skew_tuning import analyze_serpentine_delay

    res = analyze_serpentine_delay(
        n_legs=int(n_legs),
        leg_length_mm=float(leg_length_mm),
        width_mm=float(width_mm),
        spacing_mm=float(spacing_mm),
        height_mm=float(height_mm),
        thickness_mm=float(thickness_mm),
        er=float(er),
        tan_d=float(tan_d),
        z0_ohm=float(z0_ohm),
        freqs_ghz=freqs_ghz,
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_fiber_weave(
    *,
    glass_style: str = "1080",
    length_mm: float = 150.0,
    pair_pitch_mm: float = 0.35,
    routing_angle_deg: float = 0.0,
    data_rate_gbps: float = 10.0,
    max_skew_ui: float = 0.10,
    z_diff_ohm: float = 100.0,
    z_comm_ohm: float = 25.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate PCB glass-weave intra-pair skew and mixed-mode S_cd21 penalty."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.fiber_weave_skew import evaluate_fiber_weave_skew

    res = evaluate_fiber_weave_skew(
        glass_style=str(glass_style),
        length_mm=float(length_mm),
        pair_pitch_mm=float(pair_pitch_mm),
        routing_angle_deg=float(routing_angle_deg),
        data_rate_gbps=float(data_rate_gbps),
        max_skew_ui=float(max_skew_ui),
        z_diff_ohm=float(z_diff_ohm),
        z_comm_ohm=float(z_comm_ohm),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_channel_loss(
    *,
    length_mm: float = 150.0,
    width_mm: float = 0.15,
    thickness_mm: float = 0.035,
    z0_ohm: float = 50.0,
    z_actual_ohm: float = 50.0,
    f_nyq_ghz: float = 5.0,
    laminate_tier: str = "standard_fr4",
    roughness_model: str = "huray",
    n_vias: int = 2,
    loss_per_via_db: float = 0.35,
    connector_loss_db: float = 1.0,
    budget_db: float = 12.0,
    ambient_c: float = 25.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Decompose high-speed channel insertion loss and recommend laminate tier."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.channel_loss_budget import evaluate_channel_loss_budget

    res = evaluate_channel_loss_budget(
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        thickness_mm=float(thickness_mm),
        z0_ohm=float(z0_ohm),
        z_actual_ohm=float(z_actual_ohm),
        f_nyq_ghz=float(f_nyq_ghz),
        laminate_tier=str(laminate_tier),
        roughness_model=str(roughness_model),
        n_vias=int(n_vias),
        loss_per_via_db=float(loss_per_via_db),
        connector_loss_db=float(connector_loss_db),
        budget_db=float(budget_db),
        ambient_c=float(ambient_c),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_emi_filter(
    *,
    l_cm_mh: float = 2.0,
    l_leak_uh: float = 20.0,
    r_dc_ohm: float = 0.15,
    c_winding_pf: float = 15.0,
    c_x1_uf: float = 0.22,
    c_x2_uf: float = 0.22,
    c_y_nf: float = 2.2,
    esr_x_ohm: float = 0.05,
    esr_y_ohm: float = 0.10,
    esl_cap_nh: float = 5.0,
    v_mains_rms: float = 230.0,
    f_mains_hz: float = 50.0,
    leakage_limit_ma: float = 0.75,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute conducted-EMI CMC + pi-filter CM/DM insertion loss & leakage."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.emi_filter_cmc import EmiFilterSpec, analyze_emi_cmc_filter

    spec = EmiFilterSpec(
        l_cm_mh=float(l_cm_mh),
        l_leak_uh=float(l_leak_uh),
        r_dc_ohm=float(r_dc_ohm),
        c_winding_pf=float(c_winding_pf),
        c_x1_uf=float(c_x1_uf),
        c_x2_uf=float(c_x2_uf),
        c_y_nf=float(c_y_nf),
        esr_x_ohm=float(esr_x_ohm),
        esr_y_ohm=float(esr_y_ohm),
        esl_cap_nh=float(esl_cap_nh),
        v_mains_rms=float(v_mains_rms),
        f_mains_hz=float(f_mains_hz),
        leakage_limit_ma=float(leakage_limit_ma),
    )
    res = analyze_emi_cmc_filter(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_tdr_profile(
    *,
    segments: list[dict[str, Any]] | None = None,
    z_ref_ohm: float = 50.0,
    rise_time_ps: float = 35.0,
    f_max_ghz: float = 40.0,
    load_ohm: float = 50.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize TDR impedance profile Z_TDR(t) from cascaded 2-port channel segments."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.tdr_reflectometry import ChannelSegment, synthesize_tdr_profile

    raw_segs = segments or [
        {"kind": "tline", "label": "Launch", "z0_ohm": 50.0, "delay_ps": 150.0},
        {"kind": "series_l", "label": "Via", "value_nh": 1.2},
        {"kind": "tline", "label": "Main", "z0_ohm": 50.0, "delay_ps": 250.0},
    ]
    parsed = [
        ChannelSegment(
            kind=str(s.get("kind", "tline")),  # type: ignore[arg-type]
            label=str(s.get("label", "")),
            z0_ohm=float(s.get("z0_ohm", 50.0)),
            delay_ps=float(s.get("delay_ps", 100.0)),
            loss_db_per_ghz=float(s.get("loss_db_per_ghz", 0.0)),
            value_nh=float(s.get("value_nh", 0.0)),
            value_pf=float(s.get("value_pf", 0.0)),
            value_ohm=float(s.get("value_ohm", 0.0)),
        )
        for s in raw_segs
    ]
    res = synthesize_tdr_profile(
        parsed,
        z_ref_ohm=float(z_ref_ohm),
        rise_time_ps=float(rise_time_ps),
        f_max_ghz=float(f_max_ghz),
        load_ohm=float(load_ohm),
    )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_planar_spiral(
    *,
    n_turns: int = 4,
    outer_diameter_mm: float = 12.0,
    trace_width_mm: float = 0.35,
    trace_spacing_mm: float = 0.25,
    copper_thickness_mm: float = 0.035,
    n_layers: int = 1,
    layer_gap_mm: float = 0.20,
    substrate_er: float = 4.4,
    ground_distance_mm: float | None = None,
    freq_mhz: float = 13.56,
    ambient_c: float = 25.0,
    roughness_grade: str = "standard_ed",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute planar spiral PCB inductor Neumann PEEC L_dc, R_ac, C_p, f_srf & Q."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.planar_spiral_inductor import (
        PlanarSpiralSpec,
        analyze_planar_spiral_inductor,
    )

    spec = PlanarSpiralSpec(
        n_turns=int(n_turns),
        outer_diameter_mm=float(outer_diameter_mm),
        trace_width_mm=float(trace_width_mm),
        trace_spacing_mm=float(trace_spacing_mm),
        copper_thickness_mm=float(copper_thickness_mm),
        n_layers=int(n_layers),
        layer_gap_mm=float(layer_gap_mm),
        substrate_er=float(substrate_er),
        ground_distance_mm=float(ground_distance_mm) if ground_distance_mm is not None else None,
        freq_mhz=float(freq_mhz),
        ambient_c=float(ambient_c),
        roughness_grade=str(roughness_grade),
    )
    res = analyze_planar_spiral_inductor(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_channel_eye(
    *,
    data_rate_gbps: float = 10.0,
    length_mm: float = 150.0,
    loss_db_per_cm_at_5ghz: float = 0.35,
    er_nominal: float = 3.8,
    loss_tangent: float = 0.008,
    tx_amplitude_v: float = 0.8,
    tx_rise_time_ps: float = 25.0,
    tx_ffe_taps: list[float] | tuple[float, float, float] | None = None,
    ctle_dc_gain_db: float = 0.0,
    dfe_taps: int = 0,
    noise_rms_mv: float = 3.0,
    rj_rms_ps: float = 1.5,
    target_ber: float = 1.0e-12,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run causal SerDes channel eye diagram, PDA, and statistical BER estimator."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.channel_eye_ber import ChannelEyeSpec, analyze_channel_eye_ber

    taps_raw = tx_ffe_taps if tx_ffe_taps is not None else (0.0, 1.0, 0.0)
    if len(taps_raw) != 3:
        raise ValueError("tx_ffe_taps must have 3 entries (pre, main, post)")
    taps = (float(taps_raw[0]), float(taps_raw[1]), float(taps_raw[2]))
    spec = ChannelEyeSpec(
        data_rate_gbps=float(data_rate_gbps),
        length_mm=float(length_mm),
        loss_db_per_cm_at_5ghz=float(loss_db_per_cm_at_5ghz),
        er_nominal=float(er_nominal),
        loss_tangent=float(loss_tangent),
        tx_amplitude_v=float(tx_amplitude_v),
        tx_rise_time_ps=float(tx_rise_time_ps),
        tx_ffe_taps=taps,
        ctle_dc_gain_db=float(ctle_dc_gain_db),
        dfe_taps=int(dfe_taps),
        noise_rms_mv=float(noise_rms_mv),
        rj_rms_ps=float(rj_rms_ps),
        target_ber=float(target_ber),
    )
    res = analyze_channel_eye_ber(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_rf_match(
    *,
    r_load_ohm: float = 20.0,
    x_load_ohm: float = -15.0,
    z0_ohm: float = 50.0,
    freq_mhz: float = 2440.0,
    q_inductor: float = 45.0,
    q_capacitor: float = 200.0,
    f_span_ratio: float = 0.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize exact L-section RF impedance matching networks for complex loads."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.rf_matching_network import RfMatchSpec, synthesize_rf_matching_network

    spec = RfMatchSpec(
        r_load_ohm=float(r_load_ohm),
        x_load_ohm=float(x_load_ohm),
        z0_ohm=float(z0_ohm),
        freq_mhz=float(freq_mhz),
        q_inductor=float(q_inductor),
        q_capacitor=float(q_capacitor),
        f_span_ratio=float(f_span_ratio),
    )
    res = synthesize_rf_matching_network(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_mixed_mode(
    *,
    length_mm: float = 100.0,
    width_mm: float = 0.15,
    spacing_mm: float = 0.20,
    height_mm: float = 0.12,
    er: float = 3.8,
    loss_tangent: float = 0.01,
    skew_ps: float = 5.0,
    z_diff_ohm: float = 100.0,
    f_min_ghz: float = 0.1,
    f_max_ghz: float = 20.0,
    n_freqs: int = 50,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute mixed-mode 4-port differential S-parameters, skew conversion & CMRR."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.mixed_mode_sparam import (
        DiffPairMixedModeSpec,
        analyze_diff_pair_mixed_mode,
    )

    spec = DiffPairMixedModeSpec(
        length_mm=float(length_mm),
        width_mm=float(width_mm),
        spacing_mm=float(spacing_mm),
        height_mm=float(height_mm),
        er=float(er),
        loss_tangent=float(loss_tangent),
        skew_ps=float(skew_ps),
        z_diff_ohm=float(z_diff_ohm),
        f_min_ghz=float(f_min_ghz),
        f_max_ghz=float(f_max_ghz),
        n_freqs=int(n_freqs),
    )
    res = analyze_diff_pair_mixed_mode(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_touchstone_validate(
    *,
    touchstone_text: str | None = None,
    n_lines: int = 2,
    length_mm: float = 50.0,
    fmt: str = "RI",
    n_freqs: int = 24,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Validate uploaded Touchstone text or synthesize & audit an MTL .s2p/.s4p network."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.touchstone_validator import (
        export_and_validate_mtl_touchstone,
        parse_touchstone,
        validate_sparam_network,
    )

    if touchstone_text and touchstone_text.strip():
        parsed = parse_touchstone(touchstone_text)
        res = validate_sparam_network(parsed["freqs_hz"], parsed["s_matrices"])
        res["format"] = parsed["fmt"]
        res["extension"] = f".s{parsed['n_ports']}p"
    else:
        res = export_and_validate_mtl_touchstone(
            n_lines=int(n_lines),
            length_mm=float(length_mm),
            n_freqs=int(n_freqs),
            fmt=str(fmt),
        )
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_tline_fvm_2d(
    *,
    topology: str = "microstrip",
    width_mm: float = 0.35,
    height_mm: float = 0.2,
    height_top_mm: float | None = None,
    thickness_mm: float = 0.035,
    spacing_mm: float = 0.25,
    er: float = 4.2,
    soldermask_thickness_mm: float = 0.0,
    er_soldermask: float = 3.8,
    refinement: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D quasi-TEM transmission-line cross section via harmonic-mean FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d

    spec = Tline2DSpec(
        topology=topology,  # type: ignore[arg-type]
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        height_top_mm=float(height_top_mm) if height_top_mm is not None else None,
        thickness_mm=float(thickness_mm),
        spacing_mm=float(spacing_mm),
        er=float(er),
        soldermask_thickness_mm=float(soldermask_thickness_mm),
        er_soldermask=float(er_soldermask),
        refinement=int(refinement),
    )
    res = solve_tline_fvm_2d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_cable_shield(
    *,
    shield_type: str = "braid_85pct",
    outer_radius_mm: float = 3.0,
    thickness_mm: float = 0.12,
    length_m: float = 1.0,
    pigtail_length_mm: float = 0.0,
    custom_mt_nh_m: float | None = None,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate cable-shield surface transfer impedance and pigtail EMI."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.cable_shield_transfer import (
        CableShieldSpec,
        solve_cable_shield_transfer,
    )

    spec = CableShieldSpec(
        shield_type=shield_type,  # type: ignore[arg-type]
        outer_radius_mm=float(outer_radius_mm),
        thickness_mm=float(thickness_mm),
        length_m=float(length_m),
        pigtail_length_mm=float(pigtail_length_mm),
        custom_mt_nh_m=float(custom_mt_nh_m) if custom_mt_nh_m is not None else None,
    )
    res = solve_cable_shield_transfer(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_crystal_margin(
    *,
    freq_mhz: float = 24.0,
    r_m_ohm: float = 40.0,
    c_m_ff: float = 12.0,
    c_0_pf: float = 3.5,
    c_load_pf: float = 12.0,
    c_1_pf: float = 18.0,
    c_2_pf: float = 18.0,
    c_stray_pf: float = 3.0,
    gm_ms: float = 10.0,
    r_ext_ohm: float = 0.0,
    v_osc_pp_v: float = 1.2,
    dl_max_uw: float = 100.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate Pierce crystal oscillator BVD pulling, negative resistance & drive."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.crystal_oscillator_margin import (
        CrystalOscSpec,
        analyze_crystal_oscillator_margin,
    )

    spec = CrystalOscSpec(
        freq_mhz=float(freq_mhz),
        r_m_ohm=float(r_m_ohm),
        c_m_ff=float(c_m_ff),
        c_0_pf=float(c_0_pf),
        c_load_pf=float(c_load_pf),
        c_1_pf=float(c_1_pf),
        c_2_pf=float(c_2_pf),
        c_stray_pf=float(c_stray_pf),
        gm_ms=float(gm_ms),
        r_ext_ohm=float(r_ext_ohm),
        v_osc_pp_v=float(v_osc_pp_v),
        dl_max_uw=float(dl_max_uw),
    )
    res = analyze_crystal_oscillator_margin(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_bus_stub_reflection(
    *,
    protocol: str = "can_fd",
    bitrate_mbps: float = 2.0,
    trunk_length_m: float = 20.0,
    z0_ohm: float = 120.0,
    n_drops: int = 6,
    stub_length_m: float = 0.3,
    r_term_left_ohm: float = 120.0,
    r_term_right_ohm: float = 120.0,
    rise_time_ns: float = 20.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze CAN / CAN-FD / RS-485 multi-drop stub reflection and timing."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.can_rs485_stub_reflection import (
        BusStubSpec,
        analyze_bus_stub_reflection,
    )

    spec = BusStubSpec(
        protocol=protocol,  # type: ignore[arg-type]
        bitrate_mbps=float(bitrate_mbps),
        trunk_length_m=float(trunk_length_m),
        z0_ohm=float(z0_ohm),
        n_drops=int(n_drops),
        stub_length_m=float(stub_length_m),
        r_term_left_ohm=float(r_term_left_ohm),
        r_term_right_ohm=float(r_term_right_ohm),
        rise_time_ns=float(rise_time_ns),
    )
    res = analyze_bus_stub_reflection(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_patch_antenna(
    *,
    freq_ghz: float = 2.45,
    er: float = 4.4,
    tan_d: float = 0.02,
    h_mm: float = 1.6,
    z0_ohm: float = 50.0,
    delta_t_c: float = 40.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize/analyze rectangular microstrip patch antenna cavity model."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.microstrip_patch_antenna import (
        PatchAntennaSpec,
        analyze_microstrip_patch_antenna,
    )

    spec = PatchAntennaSpec(
        freq_ghz=float(freq_ghz),
        er=float(er),
        tan_d=float(tan_d),
        h_mm=float(h_mm),
        z0_ohm=float(z0_ohm),
        delta_t_c=float(delta_t_c),
    )
    res = analyze_microstrip_patch_antenna(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_wilkinson_divider(
    *,
    freq_ghz: float = 2.45,
    z0_ohm: float = 50.0,
    alpha_db_per_m: float = 0.0,
    p_in_w: float = 10.0,
    r_th_iso_k_w: float = 120.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze 3-port Wilkinson power divider even-odd S-parameters & thermal stress."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.wilkinson_power_divider import (
        WilkinsonSpec,
        analyze_wilkinson_divider,
    )

    spec = WilkinsonSpec(
        freq_ghz=float(freq_ghz),
        z0_ohm=float(z0_ohm),
        alpha_db_per_m=float(alpha_db_per_m),
        p_in_w=float(p_in_w),
        r_th_iso_k_w=float(r_th_iso_k_w),
    )
    res = analyze_wilkinson_divider(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_adc_settling(
    *,
    adc_bits: int = 16,
    v_ref_v: float = 3.3,
    t_acq_ns: float = 400.0,
    c_sh_pf: float = 30.0,
    r_sw_ohm: float = 40.0,
    r_filt_ohm: float = 22.0,
    c_filt_pf: float = 680.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze SAR ADC charge-bucket kickback settling & ENOB noise budget."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.adc_driver_settling import (
        AdcSettlingSpec,
        analyze_adc_driver_settling,
    )

    spec = AdcSettlingSpec(
        adc_bits=int(adc_bits),
        v_ref_v=float(v_ref_v),
        t_acq_ns=float(t_acq_ns),
        c_sh_pf=float(c_sh_pf),
        r_sw_ohm=float(r_sw_ohm),
        r_filt_ohm=float(r_filt_ohm),
        c_filt_pf=float(c_filt_pf),
    )
    res = analyze_adc_driver_settling(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_via_stub(
    *,
    board_thickness_mm: float = 1.6,
    active_depth_mm: float = 0.4,
    backdrill_remaining_mm: float = 0.2,
    er: float = 4.0,
    tan_d: float = 0.015,
    nyquist_ghz: float = 14.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze high-speed via stub quarter-wave resonance & backdrill trade-off."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.via_stub_resonance import (
        ViaStubSpec,
        analyze_via_stub_resonance,
    )

    spec = ViaStubSpec(
        board_thickness_mm=float(board_thickness_mm),
        active_depth_mm=float(active_depth_mm),
        backdrill_remaining_mm=float(backdrill_remaining_mm),
        er=float(er),
        tan_d=float(tan_d),
        nyquist_ghz=float(nyquist_ghz),
    )
    res = analyze_via_stub_resonance(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_branchline_90(
    *,
    freq_ghz: float = 2.45,
    z0_ohm: float = 50.0,
    alpha_db_per_m: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze 4-port 90-degree branch-line hybrid coupler even-odd S-parameters."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.branchline_coupler_90 import (
        BranchlineSpec,
        analyze_branchline_coupler,
    )

    spec = BranchlineSpec(
        freq_ghz=float(freq_ghz),
        z0_ohm=float(z0_ohm),
        alpha_db_per_m=float(alpha_db_per_m),
    )
    res = analyze_branchline_coupler(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_opamp_cload(
    *,
    gbw_mhz: float = 10.0,
    a_dc_db: float = 100.0,
    open_loop_pm_deg: float = 65.0,
    noise_gain: float = 1.0,
    r_out_ohm: float = 50.0,
    c_load_pf: float = 1000.0,
    r_iso_ohm: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze op-amp capacitive-load phase margin & minimum R_iso."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.opamp_stability_cload import (
        OpampStabilitySpec,
        analyze_opamp_cload_stability,
    )

    spec = OpampStabilitySpec(
        gbw_mhz=float(gbw_mhz),
        a_dc_db=float(a_dc_db),
        open_loop_pm_deg=float(open_loop_pm_deg),
        noise_gain=float(noise_gain),
        r_out_ohm=float(r_out_ohm),
        c_load_pf=float(c_load_pf),
        r_iso_ohm=float(r_iso_ohm),
    )
    res = analyze_opamp_cload_stability(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_coupled_filter(
    *,
    f0_ghz: float = 2.45,
    fbw: float = 0.10,
    order: int = 3,
    ripple_db: float = 0.1,
    alpha_db_per_m: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Synthesize edge-coupled microstrip BPF and evaluate exact ABCD S-parameters."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.microstrip_coupled_filter import (
        CoupledFilterSpec,
        synthesize_coupled_line_filter,
    )

    spec = CoupledFilterSpec(
        f0_ghz=float(f0_ghz),
        fbw=float(fbw),
        order=int(order),
        ripple_db=float(ripple_db),
        alpha_db_per_m=float(alpha_db_per_m),
    )
    res = synthesize_coupled_line_filter(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_enclosure_slot_se(
    *,
    enclosure_x_mm: float = 200.0,
    enclosure_y_mm: float = 150.0,
    enclosure_z_mm: float = 60.0,
    slot_length_mm: float = 30.0,
    wall_thickness_mm: float = 1.5,
    n_apertures: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate enclosure slot/ventilation-array SE & cavity eigenmodes."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.emc_enclosure_aperture_se import (
        EnclosureSlotSpec,
        analyze_enclosure_aperture_se,
    )

    spec = EnclosureSlotSpec(
        enclosure_x_mm=float(enclosure_x_mm),
        enclosure_y_mm=float(enclosure_y_mm),
        enclosure_z_mm=float(enclosure_z_mm),
        slot_length_mm=float(slot_length_mm),
        wall_thickness_mm=float(wall_thickness_mm),
        n_apertures=int(n_apertures),
    )
    res = analyze_enclosure_aperture_se(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_ddr_flyby(
    *,
    data_rate_mtps: float = 3200.0,
    vddq_v: float = 1.2,
    n_chips: int = 4,
    chip_pitch_mm: float = 14.0,
    c_pin_pf: float = 1.2,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate DDR4/DDR5 fly-by loaded impedance, skew & VTT power."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ddr_flyby_timing_skew import DdrFlybySpec, analyze_ddr_flyby_timing

    spec = DdrFlybySpec(
        data_rate_mtps=float(data_rate_mtps),
        vddq_v=float(vddq_v),
        n_chips=int(n_chips),
        chip_pitch_mm=float(chip_pitch_mm),
        c_pin_pf=float(c_pin_pf),
    )
    res = analyze_ddr_flyby_timing(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_coaxial_via(
    *,
    drill_mil: float = 10.0,
    antipad_mil: float = 28.0,
    board_thickness_mm: float = 1.6,
    er: float = 3.8,
    z0_ohm: float = 50.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate coaxial high-speed via transition & optimal antipad size."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.coaxial_via_transition import (
        CoaxialViaSpec,
        analyze_coaxial_via_transition,
    )

    spec = CoaxialViaSpec(
        drill_mil=float(drill_mil),
        antipad_mil=float(antipad_mil),
        board_thickness_mm=float(board_thickness_mm),
        er=float(er),
        z0_ohm=float(z0_ohm),
    )
    res = analyze_coaxial_via_transition(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_rat_race(
    *,
    freq_ghz: float = 2.45,
    z0_ohm: float = 50.0,
    alpha_db_per_m: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate exact 4-port 180-degree rat-race hybrid coupler S-matrix."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.rf_rat_race_coupler import RatRaceSpec, analyze_rat_race_coupler

    spec = RatRaceSpec(
        freq_ghz=float(freq_ghz),
        z0_ohm=float(z0_ohm),
        alpha_db_per_m=float(alpha_db_per_m),
    )
    res = analyze_rat_race_coupler(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_tvs_eye(
    *,
    data_rate_gbps: float = 10.0,
    z0_ohm: float = 50.0,
    c_tvs_pf: float = 0.35,
    rise_time_ps: float = 35.0,
    il_budget_db: float = 0.5,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Evaluate high-speed ESD TVS diode capacitance BW & TDR impact."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.tvs_cap_eye_impact import TvsEyeSpec, analyze_tvs_cap_eye_impact

    spec = TvsEyeSpec(
        data_rate_gbps=float(data_rate_gbps),
        z0_ohm=float(z0_ohm),
        c_tvs_pf=float(c_tvs_pf),
        rise_time_ps=float(rise_time_ps),
        il_budget_db=float(il_budget_db),
    )
    res = analyze_tvs_cap_eye_impact(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_multicond_fvm_2d(
    *,
    n_conductors: int = 3,
    topology: str = "stripline",
    width_mm: float = 0.2,
    spacing_mm: float = 0.2,
    er: float = 4.2,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve N-conductor 2D FVM cross-section Maxwell [C], [L] & NEXT."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.multiconductor_fvm_2d import (
        MultiCond2DSpec,
        solve_multiconductor_fvm_2d,
    )

    spec = MultiCond2DSpec(
        n_conductors=int(n_conductors),
        topology=topology,  # type: ignore[arg-type]
        width_mm=float(width_mm),
        spacing_mm=float(spacing_mm),
        er=float(er),
    )
    res = solve_multiconductor_fvm_2d(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_pdn_cavity_eigen(
    *,
    length_x_mm: float = 100.0,
    width_y_mm: float = 60.0,
    er: float = 4.2,
    n_modes: int = 5,
    with_center_vias: bool = False,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D Helmholtz eigenvalue PDE for PCB PDN cavity modes."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pdn_cavity_eigen_2d import (
        PdnCavityEigenSpec,
        solve_pdn_cavity_eigenmodes,
    )

    vias: tuple[tuple[float, float], ...] = ()
    if with_center_vias:
        vias = (
            (0.25 * length_x_mm, 0.5 * width_y_mm),
            (0.5 * length_x_mm, 0.5 * width_y_mm),
            (0.75 * length_x_mm, 0.5 * width_y_mm),
        )
    spec = PdnCavityEigenSpec(
        length_x_mm=float(length_x_mm),
        width_y_mm=float(width_y_mm),
        er=float(er),
        n_modes=int(n_modes),
        via_coords_mm=vias,
    )
    res = solve_pdn_cavity_eigenmodes(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_fdtd_tdr(
    *,
    z0_ohm: float = 50.0,
    z_disc_ohm: float = 35.0,
    er_eff: float = 3.2,
    load_type: str = "matched",
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate 1D exact-CFL leapfrog FDTD telegrapher TDR profile."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.fdtd_1d_tline_tdr import FdtdTdrSpec, solve_fdtd_1d_tline_tdr

    spec = FdtdTdrSpec(
        z0_ohm=float(z0_ohm),
        z_disc_ohm=float(z_disc_ohm),
        er_eff=float(er_eff),
        load_type=load_type,  # type: ignore[arg-type]
    )
    res = solve_fdtd_1d_tline_tdr(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_board_stackup_pde(
    *,
    board_x_mm: float = 100.0,
    board_y_mm: float = 60.0,
    er: float = 4.2,
    n_conductors: int = 3,
    stitch_via_count: int = 3,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run coupled 2D FVM bus RLGC + 2D PDN Helmholtz cavity PDE audit."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.board_stackup_pde_audit import (
        BoardStackupPdeSpec,
        audit_board_stackup_pde,
    )

    spec = BoardStackupPdeSpec(
        board_x_mm=float(board_x_mm),
        board_y_mm=float(board_y_mm),
        er=float(er),
        n_conductors=int(n_conductors),
        stitch_via_count=int(stitch_via_count),
    )
    res = audit_board_stackup_pde(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_lhs_si_yield(
    *,
    topology: str = "microstrip",
    z_target_ohm: float = 50.0,
    width_mm: float = 0.35,
    height_mm: float = 0.2,
    er: float = 4.2,
    n_samples: int = 400,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Run stratified LHS quasi-Monte-Carlo impedance yield & sensitivity."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.lhs_monte_carlo_si_yield import (
        LhsSiYieldSpec,
        analyze_lhs_si_yield,
    )

    spec = LhsSiYieldSpec(
        topology=topology,  # type: ignore[arg-type]
        z_target_ohm=float(z_target_ohm),
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        er=float(er),
        n_samples=int(n_samples),
    )
    res = analyze_lhs_si_yield(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_redheffer_cascade(
    *,
    z0_ohm: float = 50.0,
    len1_mm: float = 40.0,
    len2_mm: float = 40.0,
    c_via_pf: float = 0.3,
    l_pkg_nh: float = 0.5,
    f_max_ghz: float = 20.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute unconditionally stable Redheffer star-product channel S-params."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.coupled_s_param_cascade_nport import (
        RedhefferChannelSpec,
        solve_redheffer_cascade,
    )

    spec = RedhefferChannelSpec(
        z0_ohm=float(z0_ohm),
        len1_mm=float(len1_mm),
        len2_mm=float(len2_mm),
        c_via_pf=float(c_via_pf),
        l_pkg_nh=float(l_pkg_nh),
        f_max_ghz=float(f_max_ghz),
    )
    res = solve_redheffer_cascade(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_serdes_eq_ber(
    *,
    data_rate_gbps: float = 28.0,
    il_nyq_db: float = 14.0,
    ctle_boost_db: float = 6.0,
    dfe_taps: int = 2,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute SerDes pulse response, FFE/CTLE/DFE eye & statistical BER."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.serdes_pulse_eq_ber import SerdesEqSpec, analyze_serdes_pulse_eq_ber

    spec = SerdesEqSpec(
        data_rate_gbps=float(data_rate_gbps),
        il_nyq_db=float(il_nyq_db),
        ctle_boost_db=float(ctle_boost_db),
        dfe_taps=int(dfe_taps),
    )
    res = analyze_serdes_pulse_eq_ber(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_siw_waveguide(
    *,
    width_siw_mm: float = 12.0,
    height_mm: float = 0.5,
    er: float = 3.55,
    freq_ghz: float = 12.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze PCB Substrate-Integrated Waveguide (SIW) modes & dispersion."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.waveguide_coax_modes import SiwWaveguideSpec, analyze_siw_waveguide

    spec = SiwWaveguideSpec(
        width_siw_mm=float(width_siw_mm),
        height_mm=float(height_mm),
        er=float(er),
        freq_ghz=float(freq_ghz),
    )
    res = analyze_siw_waveguide(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_meander_delay(
    *,
    leg_length_mm: float = 8.0,
    n_legs: int = 8,
    spacing_mm: float = 0.25,
    dielectric_h_mm: float = 0.2,
    er_eff: float = 3.5,
    rise_time_ps: float = 80.0,
    z0_ohm: float = 50.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Analyze serpentine meander self-coupling delay via coupled ABCD cascade."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.planar_meander_delay_coupling import (
        MeanderDelaySpec,
        analyze_meander_self_coupling,
    )

    spec = MeanderDelaySpec(
        leg_length_mm=float(leg_length_mm),
        n_legs=int(n_legs),
        spacing_mm=float(spacing_mm),
        dielectric_h_mm=float(dielectric_h_mm),
        er_eff=float(er_eff),
        rise_time_ps=float(rise_time_ps),
        z0_ohm=float(z0_ohm),
    )
    res = analyze_meander_self_coupling(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_soldermask_fvm(
    *,
    topology: str = "microstrip",
    width_mm: float = 0.35,
    height_mm: float = 0.20,
    thickness_mm: float = 0.035,
    spacing_mm: float = 0.25,
    er_substrate: float = 4.2,
    soldermask_thickness_mm: float = 0.025,
    er_soldermask: float = 3.8,
    target_z0_ohm: float | None = None,
    refinement: int = 1,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compare bare vs conformal solder-mask cross-section via 2D Laplace FVM."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.pcb_solder_mask_er_fvm import (
        SolderMaskFvmSpec,
        solve_pcb_solder_mask_fvm,
    )

    spec = SolderMaskFvmSpec(
        topology=topology,  # type: ignore[arg-type]
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        thickness_mm=float(thickness_mm),
        spacing_mm=float(spacing_mm),
        er_substrate=float(er_substrate),
        soldermask_thickness_mm=float(soldermask_thickness_mm),
        er_soldermask=float(er_soldermask),
        target_z0_ohm=None if target_z0_ohm is None else float(target_z0_ohm),
        refinement=int(refinement),
    )
    res = solve_pcb_solder_mask_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_ac_proximity_fvm(
    *,
    width_mm: float = 0.50,
    thickness_mm: float = 0.070,
    spacing_mm: float = 0.25,
    freq_mhz: float = 1.0,
    mode: str = "anti_phase",
    nx: int = 8,
    ny: int = 4,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Solve 2D coupled AC skin & proximity complex MQS filament system."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ac_proximity_2d_complex_fvm import (
        AcProximity2DSpec,
        solve_ac_proximity_2d_complex_fvm,
    )

    spec = AcProximity2DSpec(
        width_mm=float(width_mm),
        thickness_mm=float(thickness_mm),
        spacing_mm=float(spacing_mm),
        freq_mhz=float(freq_mhz),
        mode=mode,  # type: ignore[arg-type]
        nx=int(nx),
        ny=int(ny),
    )
    res = solve_ac_proximity_2d_complex_fvm(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_ibis_lossy_eye(
    *,
    v_dd_v: float = 1.8,
    line_length_mm: float = 150.0,
    data_rate_gbps: float = 4.0,
    r_term_ohm: float = 50.0,
    c_load_pf: float = 0.25,
    alpha_skin_db_per_m_sqrt_ghz: float = 8.0,
    alpha_diel_db_per_m_ghz: float = 14.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Simulate nonlinear IBIS driver over a causal dispersive lossy channel."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.ibis_lossy_channel_transient import (
        IbisLossyChannelSpec,
        solve_ibis_lossy_channel_transient,
    )

    spec = IbisLossyChannelSpec(
        v_dd_v=float(v_dd_v),
        line_length_mm=float(line_length_mm),
        data_rate_gbps=float(data_rate_gbps),
        r_term_ohm=float(r_term_ohm),
        c_load_pf=float(c_load_pf),
        alpha_skin_db_per_m_sqrt_ghz=float(alpha_skin_db_per_m_sqrt_ghz),
        alpha_diel_db_per_m_ghz=float(alpha_diel_db_per_m_ghz),
    )
    res = solve_ibis_lossy_channel_transient(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_impedance_tune_fvm(
    *,
    topology: str = "microstrip",
    target_z0_ohm: float = 50.0,
    initial_width_mm: float = 0.25,
    height_mm: float = 0.20,
    er: float = 4.2,
    soldermask_thickness_mm: float = 0.020,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Iteratively tune trace width via 2D FVM secant root-finding."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.board_trace_impedance_tuning_loop import (
        ImpedanceTuneSpec,
        solve_impedance_tuning_loop,
    )

    spec = ImpedanceTuneSpec(
        topology=topology,  # type: ignore[arg-type]
        target_z0_ohm=float(target_z0_ohm),
        initial_width_mm=float(initial_width_mm),
        height_mm=float(height_mm),
        er=float(er),
        soldermask_thickness_mm=float(soldermask_thickness_mm),
    )
    res = solve_impedance_tuning_loop(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


def run_signal_mixed_mode_4p(
    *,
    length_mm: float = 50.0,
    z_even_ohm: float = 62.0,
    z_odd_ohm: float = 42.0,
    freq_ghz: float = 5.0,
    skew_ps: float = 0.0,
    surface: str = "ext_ui",
) -> dict[str, Any]:
    """Compute exact 4-port coupled mixed-mode S-parameters."""
    from eprjphys.core.watermark import build_payload as build_wm_payload
    from eprjphys.core.watermark import seal_structured_dict
    from eprjphys.solvers.modal_s_param_mixed_mode_2d import (
        MixedMode2DSpec,
        solve_mixed_mode_s_params,
    )

    spec = MixedMode2DSpec(
        length_mm=float(length_mm),
        z_even_ohm=float(z_even_ohm),
        z_odd_ohm=float(z_odd_ohm),
        freq_ghz=float(freq_ghz),
        skew_ps=float(skew_ps),
    )
    res = solve_mixed_mode_s_params(spec)
    out: dict[str, Any] = {"ok": True, **res}
    return seal_structured_dict(out, build_wm_payload(surface=surface, carrier="struct_seal"))


__all__ = [
    "run_gnd_noise",
    "run_impedance",
    "run_jlc_impedance_calc",
    "run_signal_ac_proximity_fvm",
    "run_signal_adc_settling",
    "run_signal_board_stackup_pde",
    "run_signal_branchline_90",
    "run_signal_bus_stub_reflection",
    "run_signal_cable_shield",
    "run_signal_coaxial_via",
    "run_signal_coupled_filter",
    "run_signal_ddr_flyby",
    "run_signal_enclosure_slot_se",
    "run_signal_fdtd_tdr",
    "run_signal_ibis_lossy_eye",
    "run_signal_impedance_tune_fvm",
    "run_signal_meander_delay",
    "run_signal_mixed_mode_4p",
    "run_signal_multicond_fvm_2d",
    "run_signal_opamp_cload",
    "run_signal_patch_antenna",
    "run_signal_pdn_cavity_eigen",
    "run_signal_rat_race",
    "run_signal_redheffer_cascade",
    "run_signal_serdes_eq_ber",
    "run_signal_siw_waveguide",
    "run_signal_soldermask_fvm",
    "run_signal_tvs_eye",
    "run_signal_via_stub",
    "run_signal_wilkinson_divider",
    "run_signal_channel_eye",
    "run_signal_channel_loss",
    "run_signal_coverage",
    "run_signal_crystal_margin",
    "run_signal_diff_mode_on_board",
    "run_signal_diff_via_pair",
    "run_signal_emi_filter",
    "run_signal_emi_radiated_on_board",
    "run_signal_equalization",
    "run_signal_esd_tvs_clamp",
    "run_signal_fiber_weave",
    "run_signal_ibis_multidrop",
    "run_signal_ibis_ssn",
    "run_signal_mixed_mode",
    "run_signal_mtl_crosstalk",
    "run_signal_planar_spiral",
    "run_signal_return_via_spacing",
    "run_signal_rf_match",
    "run_signal_serpentine_delay",
    "run_signal_tdr_profile",
    "run_signal_tline_fvm_2d",
    "run_signal_touchstone_validate",
    "run_signal_impedance_yield",
    "run_signal_lhs_si_yield",
    "run_signal_vector_fit",
    "run_signal_exposure",
    "run_signal_fabband",
    "run_signal_foil_ac",
    "run_signal_foil_ac_on_board",
    "run_signal_gndnoise",
    "run_signal_ibis_boundary",
    "run_signal_ibis_boundary_on_board",
    "run_signal_impedance",
    "run_signal_loopstudy",
    "run_signal_netlist",
    "run_signal_tradeoff",
    "run_signal_waveform",
    "run_signal_xtalk",
]
