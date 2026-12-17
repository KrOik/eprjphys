"""Common deterministic board studies for CI, daemon, CLI and MCP."""

from dataclasses import replace

import numpy as np

from eprjphys.core.interface_profiles import GENERIC, PROFILES, match_interface_profile
from eprjphys.core.readiness import evaluate_board_readiness
from eprjphys.core.telemetry import get_telemetry_tracker

from .impedance import (
    _resolve_layer_transmission_geometry,
    detect_topology_diff_pairs,
    scan_board_impedance,
)
from .pdn_ic_target import evaluate_pdn_targets
from .si_channel import analyze_channel
from .si_crosstalk import scan_crosstalk
from .si_export import export_bus
from .si_route import build_lane, topology_edges
from .stackup_comparison import compare_stackups
from .xs_field_2d import extract_cross_section, solve_cross_section


def _profile(board, name, config):
    cls = board.net_class(name)
    explicit = config.get("profile") or getattr(cls, "interface_profile", None)
    if explicit and explicit not in PROFILES:
        raise ValueError(f"Unknown profile {explicit}. Choose from {', '.join(PROFILES)}")
    refs = {p.refdes for p in board.pads_on_net(name)}
    devices = " ".join(c.part_class + " " + c.value for c in board.components if c.refdes in refs)
    profile = (
        PROFILES.get(explicit)
        or match_interface_profile(name, getattr(cls, "name", ""), devices)
        or GENERIC
    )
    overrides = dict(config.get("profile_overrides", {}))
    for key in (
        "rise_ps",
        "equalization",
        "ctle_max_db",
        "dfe_taps",
        "dfe_limit",
        "rj_ps",
        "dj_ps",
        "eye_ber",
        "max_scd21_db",
        "max_sdc21_db",
    ):
        if key in config:
            overrides[key] = config[key]
    if overrides:
        profile = replace(profile, **overrides, budget_source="assumption")
    if min(profile.rate_gbps, profile.rise_ps, profile.tx_ohm, profile.rx_ohm) <= 0:
        raise ValueError("Invalid interface parameters")
    return profile


def _lanes(board, report, config):
    pairs = [(c.pos_net, c.neg_net) for c in report.diff_pair_checks]
    paired = {n for p in pairs for n in p}
    # Explicit pin-labelled nets (e.g. the STM32 demo's D+_PA12/D-_PA11)
    # do not have complementary suffixes. Use the same topology evidence as
    # auto-selection, without adding any nets the caller did not request.
    if config.get("nets") and len(set(report.scanned_nets) - paired) >= 2:
        traces = {n: board.traces_on_net(n) for n in report.scanned_nets}
        for _, p, n in detect_topology_diff_pairs(board, traces, paired):
            pairs.append((p, n))
            paired.update((p, n))
    selected = pairs + [(n,) for n in report.scanned_nets if n not in paired]
    edges = topology_edges(board)
    lanes = []
    profiles = []
    skipped = []
    res_overrides = config.get("series_resistance_overrides")
    if res_overrides is not None and not isinstance(res_overrides, dict):
        raise ValueError("series_resistance_overrides must be an object mapping refdes to ohms")
    raw_default_res = config.get("default_series_resistance_ohm")
    default_res_ohm = 22.0
    if raw_default_res is not None:
        default_res_ohm = float(raw_default_res)
        if not np.isfinite(default_res_ohm) or default_res_ohm < 0:
            raise ValueError("default_series_resistance_ohm must be a non-negative number")
    for names in selected:
        prof = _profile(board, names[0], config)
        try:
            lane = build_lane(
                board,
                names,
                edges=edges,
                roughness=config.get("roughness", "hvlp"),
                backdrill_to_layer=config.get("backdrill_to_layer"),
                series_resistance_overrides=res_overrides,
                default_series_resistance_ohm=default_res_ohm,
            )
        except ValueError as exc:
            skipped.append(dict(nets=names, reason=str(exc)))
            continue
        lanes.append(lane)
        profiles.append(prof)
    return lanes, profiles, skipped


def _pick(data, keys):
    return {k: data[k] for k in keys.split() if k in data}


def study_board(board, intent, cfg):
    """Apply the same assembly and physical stack to a study and its layout checks."""
    if cfg.get("variant"):
        board = board.assembly(cfg["variant"])
    preset = cfg.get("stackup_preset") or intent.stackup_preset
    if preset:
        from eprjphys.core.stackup_presets import apply_stackup_preset

        board = apply_stackup_preset(board, preset)
    return board


def run_study(board, intent, action, config=None, *, surface="cli"):
    cfg = config or {}
    if not isinstance(cfg, dict):
        raise ValueError("Supply a configuration object")
    board = study_board(board, intent, cfg)
    nets = cfg.get("nets")
    if nets is not None and (
        not isinstance(nets, list) or not all(isinstance(n, str) for n in nets)
    ):
        raise ValueError("nets must be an array of names")
    top = cfg.get("top_n", 20)
    if not isinstance(top, int) or top < 1:
        raise ValueError("top_n must be a positive integer")
    if action not in (
        "readiness",
        "pdntarget",
        "xtalk",
        "fabband",
        "netlist",
        "waveform",
        "channel",
    ):
        raise ValueError(f"Unknown study {action}")
    get_telemetry_tracker().track("solver." + action, surface="solver", status="ok")
    if action == "readiness":
        return evaluate_board_readiness(board, intent, cfg.get("category", "all"))
    if action == "pdntarget":
        return evaluate_pdn_targets(
            board,
            intent,
            **_pick(
                cfg, "ripple_pct step_a points f_min_hz f_max_hz mask source_r_ohm source_l_nh"
            ),
        )
    if action == "xtalk":
        return scan_crosstalk(board, nets, **_pick(cfg, "rise_ps threshold_pct refine top_n"))
    report = scan_board_impedance(
        board,
        nets=nets,
        top_n=max(top, len(board.traces), 1),
        include_fab_band=action == "fabband",
        field_backend=cfg.get("backend", "auto"),
        field_resolution=cfg.get("resolution", 6),
        **_pick(
            cfg, "tolerance_pct se_target_ohm solver process stackup_preset include_soldermask"
        ),
    )
    if action == "fabband":
        result = report.to_compact_dict(top_n=top)
        checks = report.single_ended_checks + report.diff_pair_checks
        result["fab_band_violations_count"] = sum(
            1 for c in checks if c.fab_band and c.fab_band["status"] != "inside"
        )
        if cfg.get("compare", True):
            result["stackups"] = compare_stackups(
                board, report, cfg.get("tolerance_pct", 10), **cfg.get("process", {})
            )
        if cfg.get("fields") and report.single_ended_checks:
            net = next(n for n in (nets or report.scanned_nets) if n in report.scanned_nets)
            seg = max(
                board.traces_on_net(net),
                key=lambda t: np.linalg.norm(np.subtract(t.end_mm, t.start_mm)),
            )
            geom = replace(
                _resolve_layer_transmission_geometry(board, seg.layer),
                include_soldermask=report.include_soldermask,
                etch_factor=4 if report.include_soldermask else None,
            )
            dp = next((c for c in report.diff_pair_checks if net in (c.pos_net, c.neg_net)), None)
            section = extract_cross_section(
                board, seg, geom, dp.gap_mm if dp and dp.gap_mm else None
            )
            result["section"] = dict(
                net=net,
                layer=seg.layer,
                **solve_cross_section(
                    section,
                    fields=True,
                    backend=cfg.get("backend", "auto"),
                    resolution=cfg.get("resolution", 6),
                ),
            )
        return result
    lanes, profiles, skipped = _lanes(board, report, cfg)
    if action == "netlist":
        if not lanes:
            raise ValueError(f"No exportable lanes. {skipped}")
        points = cfg.get("points", 513)
        fmax = cfg.get("f_max_hz") or max(
            max(p.nyquist_hz * 5, 1.5e12 / p.rise_ps) for p in profiles
        )
        if not 33 <= points <= 32769 or not 0 < fmax <= 1e12:
            raise ValueError("Invalid export grid")
        metadata = "Board stackup (mm, er) " + ", ".join(
            f"{layer.name} {layer.thickness_m * 1000:g} {layer.permittivity or '-'}"
            for layer in board.ordered_stackup()
        )
        return dict(
            skipped=skipped,
            warnings=sorted({w for lane in lanes for w in lane.warnings}),
            **export_bus(
                lanes,
                profiles,
                np.linspace(0, fmax, points),
                metadata,
                surface=surface,
                **_pick(cfg, "version ref connector_ends"),
            ),
        )
    results = [
        analyze_channel(lane, p, **_pick(cfg, "points f_max_hz connector_ends spectrum ref"))
        for lane, p in zip(lanes, profiles, strict=True)
    ]
    mixed = [r["mixed_mode"] for r in results if "mixed_mode" in r]
    receivers = [r["equalization"]["after"] for r in results]
    return dict(
        lanes=results,
        max_lane_scd21_db=max(
            (m["scd21_db"] for m in mixed if m["scd21_db"] is not None), default=None
        ),
        max_lane_sdc21_db=max(
            (m["sdc21_db"] for m in mixed if m["sdc21_db"] is not None), default=None
        ),
        min_lane_sdd21_db=min(
            (m["sdd21_db"] for m in mixed if m["sdd21_db"] is not None), default=None
        ),
        max_lane_sdd11_db=max(
            (m["sdd11_db"] for m in mixed if m["sdd11_db"] is not None), default=None
        ),
        min_lane_pda_height_mv=min((r["height_mv"] for r in receivers), default=None),
        min_lane_pda_width_ui=min((r["width_ui"] for r in receivers), default=None),
        skipped=skipped,
        source="estimate",
        worst_lane_insertion_loss_db=max((r["insertion_loss_db"] for r in results), default=None),
        min_lane_eye_height_mv=min((r["eye"]["height_mv"] for r in results), default=None),
    )


CHANNEL_UNITS = {
    "max_lane_scd21_db": "dB",
    "max_lane_sdc21_db": "dB",
    "min_lane_sdd21_db": "dB",
    "max_lane_sdd11_db": "dB",
    "min_lane_pda_height_mv": "mV",
    "min_lane_pda_width_ui": "UI",
    "worst_lane_insertion_loss_db": "dB",
    "min_lane_eye_height_mv": "mV",
}

METRIC_UNITS = {
    **CHANNEL_UNITS,
    "max_next_pct": "%",
    "max_fext_pct": "%",
    "fab_band_violations_count": "count",
    "worst_ic_pdn_ratio": "x",
}


def study_metrics(board, intent, requested=None):
    wanted = set(requested or METRIC_UNITS)
    result = {}
    for action, keys in (
        ("channel", tuple(CHANNEL_UNITS)),
        ("fabband", ("fab_band_violations_count",)),
        ("xtalk", ("max_next_pct", "max_fext_pct")),
        ("pdntarget", ("worst_ic_pdn_ratio",)),
    ):
        if wanted.intersection(keys):
            data = run_study(board, intent, action, dict(spectrum=False, compare=False))
            for k in keys:
                result[k] = None if data.get("skipped") else data[k]
    return result
