"""Transport-agnostic signal integrity, impedance, return-path, crosstalk, and GND noise."""

import inspect
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.adapters import load_board
from eprjphys.core.intent import load_power_intent
from eprjphys.core.payload import dumps_canonical, normalize_path_str
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.orchestration.board_studies import file_study
from eprjphys.services.power_service import run_field_preview
from eprjphys.solvers.gnd_return import (
    auto_identify_gnd_noise_setup,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.impedance import (
    calculate_jlc_impedance,
    scan_board_impedance,
    solve_jlc_trace_width,
)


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
    if hasattr(pipeline, "run_jlc_impedance_calc"):
        return _call_supported(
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
    if width_mm is not None:
        calc_res = calculate_jlc_impedance(
            width_mm=float(width_mm),
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            include_soldermask=include_soldermask,
        )
        return {"calculator_mode": "calculate", **calc_res.to_dict()}
    if target_ohm is not None:
        solved = solve_jlc_trace_width(
            target_ohm=float(target_ohm),
            differential=differential,
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            include_soldermask=include_soldermask,
        )
        if solved is None:
            raise ValueError(f"Could not synthesize trace width for target {target_ohm} ohm.")
        return {
            "calculator_mode": "synthesize",
            "target_ohm": float(target_ohm),
            **solved.to_dict(),
        }
    raise ValueError("Provide either width_mm or target_ohm for JLC impedance calculator.")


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
    if hasattr(pipeline, "run_impedance_scan"):
        res = _call_supported(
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

    board = load_board(board_path)
    report = scan_board_impedance(
        board,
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
    )
    summary = report.to_compact_dict(top_n=top_n)
    if board.parse_warnings:
        summary["parse_warnings"] = list(board.parse_warnings)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(out_json)
    return summary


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
        if hasattr(pipeline, "identify_board_gnd_noise"):
            out = pipeline.identify_board_gnd_noise(
                board_path,
                gnd_net=cfg_map.get("gnd_net"),
                intent_path=intent_path,
                surface=surface,
            )
        else:
            board = load_board(board_path)
            folder = board_path if board_path.is_dir() else board_path.parent
            sibling = folder / "power-intent.yaml"
            source = intent_path or (sibling if sibling.is_file() else None)
            eff_intent = load_power_intent(source) if source is not None else None
            out = seal_structured_dict(
                auto_identify_gnd_noise_setup(
                    board,
                    gnd_net=cfg_map.get("gnd_net"),
                    intent=eff_intent,
                ).to_dict(),
                build_watermark_payload(surface=surface),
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

    if hasattr(pipeline, "run_gnd_noise_scan"):
        return pipeline.run_gnd_noise_scan(
            board_path,
            surface=surface,
            config=cfg_map,
            intent_path=intent_path,
            out_json=out_json,
            pretty=pretty,
        )

    board = load_board(board_path)
    sibling = (board_path if board_path.is_dir() else board_path.parent) / "power-intent.yaml"
    source = intent_path or (sibling if sibling.is_file() else None)
    eff_intent = load_power_intent(source) if source is not None else None
    scan_res = solve_gnd_return_noise_scan(
        board,
        parse_gnd_scan_config(cfg_map),
        intent=eff_intent,
    )
    out = seal_structured_dict(scan_res.to_dict(), build_watermark_payload(surface=surface))
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(out, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        out["out_json"] = normalize_path_str(out_json)
    return out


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
