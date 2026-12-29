"""Common deterministic board studies for CI, daemon, CLI and MCP."""

import json
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace

import numpy as np

from eprjphys.core.interface_profiles import GENERIC, PROFILES, match_interface_profile
from eprjphys.core.ota_registry import get_active_ota_snapshot
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.progressive import StageSpec
from eprjphys.core.readiness import evaluate_board_readiness
from eprjphys.core.telemetry import get_telemetry_tracker

from .impedance import (
    _resolve_layer_transmission_geometry,
    detect_topology_diff_pairs,
    scan_board_impedance,
)
from .parallel_pool import ParallelSweepExecutor
from .pdn_ic_target import evaluate_pdn_targets
from .progressive_hooks import check_solver_cancelled, study_progress
from .si_channel import _eye, _receiver_params, analyze_channel
from .si_export import export_bus
from .si_eye import receiver_eye
from .si_line_rlgc import roughness_parameters
from .si_pair import ReferenceCuts
from .si_route import RouteIndex, build_lane, topology_edges
from .stackup_comparison import compare_stackups
from .xs_field_2d import NoReferenceGround, extract_cross_section, solve_cross_section


def study_stages(action):
    stages = []
    if action in {"channel", "waveform", "netlist", "fabband"}:
        stages.append(("study_impedance", "提取走线阻抗", 3))
    if action in {"channel", "waveform", "netlist"}:
        stages.append(("study_lanes", "提取信道路径", 5))
    if action == "pdntarget":
        stages.append(("mesh_ports", "提取有效负载的去耦路径", 6))
    labels = {
        "pdntarget": "计算目标阻抗",
        "xtalk": "检查邻线串扰",
        "exposure": "扫描干扰源与邻线",
        "hazards": "检查覆铜和器件通道",
        "tradeoff": "比较差分截面",
        "fabband": "计算制程公差与截面场",
        "netlist": "导出信道模型",
        "channel": "计算信道与眼图",
        "waveform": "计算信道与眼图",
    }
    stages.append(("study_solve", labels[action], 6))
    return [StageSpec(key, label, weight, weight * 1000) for key, label, weight in stages]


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
    # Plane unions depend only on this study's assembly and stackup. Reuse
    # the exact cuts for every differential lane, including export studies.
    references = None
    route_index = RouteIndex(board) if selected else None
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
    for index, names in enumerate(selected):
        study_progress("study_lanes", f"提取 {' / '.join(names)}", index, len(selected))
        prof = _profile(board, names[0], config)
        try:
            if (
                references is None
                and (len(names) == 2 or board.polygons)
                and all(route_index.traces.get(net) for net in names)
            ):
                references = ReferenceCuts(board)
            lane = build_lane(
                board,
                names,
                edges=edges,
                references=references,
                route_index=route_index,
                roughness=config.get("roughness", "hvlp"),
                roughness_model=config.get("roughness_model", "huray"),
                rq_um=config.get("rq_um"),
                backdrill_to_layer=config.get("backdrill_to_layer"),
                series_resistance_overrides=res_overrides,
                default_series_resistance_ohm=default_res_ohm,
                include_soldermask=report.include_soldermask,
            )
        except ValueError as exc:
            skipped.append(dict(nets=names, reason=str(exc)))
            continue
        lanes.append(lane)
        profiles.append(prof)
    return lanes, profiles, skipped


def _pick(data, keys):
    return {k: data[k] for k in keys.split() if k in data}


_active_channels = ContextVar("active_channels", default=None)
_ROUTE_KEYS = (
    "variant stackup_preset nets roughness roughness_model rq_um backdrill_to_layer "
    "series_resistance_overrides default_series_resistance_ohm backend resolution "
    "tolerance_pct se_target_ohm solver process include_soldermask top_n"
)


class ChannelCache:
    """One bounded working set per immutable, inspected board. No global PCB keys."""

    def __init__(self):
        self.lock = threading.Lock()
        self.record = None

    @contextmanager
    def scope(self, board):
        token = _active_channels.set((board, self))
        try:
            yield
        finally:
            _active_channels.reset(token)

    def lookup(self, board, key):
        with self.lock:
            record = self.record
        if record and record[0] is board and record[1] == key:
            return record[2:]
        return None

    def publish(self, board, key, lanes, skipped, grid, responses):
        check_solver_cancelled()
        with self.lock:
            self.record = (board, key, lanes, skipped, grid, responses)


def _channel_batch(options, batch):
    return [
        (i, analyze_channel(lane, profile, _previous=old, **options))
        for i, lane, profile, old in batch
    ]


def _receiver_batch(points, batch):
    # Transfer only the complex transfer vector, never all the cached
    # multiport matrices, TDR plots and routes, on receiver edits.
    updates = []
    for index, limit, h, profile, refresh_eye in batch:
        f = np.linspace(0, limit, points)
        eye = _eye(f, h, profile) if refresh_eye else None
        sbr = receiver_eye(f, h, profile)
        updates.append((index, (eye, sbr)))
    return updates


def _channel_executor():
    return ParallelSweepExecutor(max_workers=6, worker_memory_mb=384, max_blas_threads=1)


def _prepare_workers(board, cfg):
    budget = current_performance_budget()
    points = cfg.get("points", 1025)
    if (
        budget
        and cfg.get("spectrum") is False
        and isinstance(points, int)
        and 33 <= points <= 4097
        and len(board.traces) >= 5000
        and not cfg.get("nets")
        and len(board.nets) >= 50
    ):
        _channel_executor().warm_async(24, points * len(board.traces))


def _solve_channels(lanes, profiles, cfg, *, previous=None, keep=False):
    """Distribute independent channels, never split a lane or change its sample grid."""
    options = _pick(cfg, "points f_max_hz connector_ends spectrum ref")
    points = options.get("points", 1025)
    if keep:
        options["_keep"] = True
    items = [
        (i, lane, p, previous[i] if previous is not None else None)
        for i, (lane, p) in enumerate(zip(lanes, profiles, strict=True))
    ]
    if previous is not None and all(p == prior.profile for _, _, p, prior in items):
        study_progress("study_solve", "复用已验证的信道响应", len(items), len(items))
        return previous
    if previous is not None and all(
        (
            p.rate_gbps,
            p.rise_ps,
            p.tx_ohm,
            p.rx_ohm,
            p.rx_pf,
            p.is_terminated_swing,
            options.get("ref") or (p.target_z0_ohm, p.target_zdiff_ohm),
        )
        == (
            old.profile.rate_gbps,
            old.profile.rise_ps,
            old.profile.tx_ohm,
            old.profile.rx_ohm,
            old.profile.rx_pf,
            old.profile.is_terminated_swing,
            options.get("ref") or (old.profile.target_z0_ohm, old.profile.target_zdiff_ohm),
        )
        for _, _, p, old in items
    ):
        edits = []
        for i, _, p, old in items:
            if _receiver_params(p) != _receiver_params(old.profile):
                limit = options.get("f_max_hz") or max(5 * p.nyquist_hz, 1.5e12 / p.rise_ps)
                refresh = (p.min_eye_mv, p.swing_mv) != (
                    old.profile.min_eye_mv,
                    old.profile.swing_mv,
                )
                edits.append((i, limit, old.transfer, p, refresh))
        changes = {}
        if len(edits) >= 24 and current_performance_budget():
            done = 0

            def edited(batch, result):
                nonlocal done
                changes.update(result)
                done += len(batch)
                study_progress("study_solve", f"更新接收机 {done}/{len(edits)}", done, len(edits))

            _channel_executor().map_batches(
                _receiver_batch,
                points,
                edits,
                work_size=len(edits) * points * 12,
                on_batch_done=edited,
                chunks_per_worker=8,
            )
        results = []
        for i, lane, p, old in items:
            check_solver_cancelled()
            if not changes:
                study_progress("study_solve", "更新信道指标", i, len(items))
            results.append(
                analyze_channel(lane, p, _previous=old, _receiver=changes.get(i), **options)
            )
        return results
    # Transport full spectra as contiguous numeric columns. Bound the extra
    # in-flight buffers (frequency, H and up to 16 complex S parameters).
    spectrum = options.get("spectrum", True)
    if (
        current_performance_budget()
        and len(items) >= 24
        and isinstance(points, int)
        and 33 <= points <= 4097
        and (not spectrum or (not keep and len(items) * points * 35 * 8 <= 128 * 1024**2))
    ):
        executor = _channel_executor()

        def cost(item):
            lane = item[1]
            # Four-port cascades are more expensive than a two-port product.
            return 12 + 8 * len(lane.sections or ()) + sum(len(chain) for chain in lane.modes)

        work = points * sum(map(cost, items))
        plan = executor.plan(len(items), work)
        if plan.backend == "process" and plan.workers > 1:
            if spectrum:
                options["_array_spectrum"] = True
            # Feed expensive cascades first. Small leases allow fast workers
            # to claim another batch while a long differential pair finishes.
            ordered = sorted(items, key=cost, reverse=True)
            chunks_per_worker = min(12, max(1, len(items) // (4 * plan.workers)))
            # Interleave costly lanes for small, single-wave sweeps too.
            n = plan.workers * chunks_per_worker
            spans = [(i * len(items) // n, (i + 1) * len(items) // n) for i in range(n)]
            remaining = iter(ordered)
            ordered = [None] * len(items)
            for offset in range((len(items) + n - 1) // n):
                for lo, hi in spans:
                    if lo + offset < hi:
                        ordered[lo + offset] = next(remaining)
            done = 0

            def completed(batch, _result):
                nonlocal done
                done += len(batch)
                detail = f"已求解 {done}/{len(items)} 条信道"
                study_progress("study_solve", detail, done, len(items))

            study_progress("study_solve", f"并行求解 {len(items)} 条信道", 0, len(items))
            chunks = executor.map_batches(
                _channel_batch,
                options,
                ordered,
                work_size=work,
                on_batch_done=completed,
                **({"chunks_per_worker": chunks_per_worker} if chunks_per_worker > 1 else {}),
            )
            results = [None] * len(items)
            for chunk in chunks:
                for i, result in chunk:
                    if spectrum:
                        result["spectrum"] = {
                            key: column.tolist() for key, column in result["spectrum"].items()
                        }
                    results[i] = result
            return results
    results = []
    for index, lane, profile, old in items:
        study_progress("study_solve", f"求解 {' / '.join(lane.nets)}", index, len(items))
        results.append(analyze_channel(lane, profile, _previous=old, **options))
    return results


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
    source_board = board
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
        "exposure",
        "hazards",
        "tradeoff",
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
        pdn_cfg = dict(cfg)
        rise_ns = pdn_cfg.get("rise_time_ns")
        bga_nh = pdn_cfg.get("bga_loop_nh")
        if rise_ns is not None:
            rise_ns = float(rise_ns)
            if not np.isfinite(rise_ns) or rise_ns <= 0:
                raise ValueError("rise_time_ns must be positive")
            if "f_max_hz" not in pdn_cfg:
                # Three times the 0.35/Tr knee unless an explicit sweep overrides it.
                f_min_eff = float(pdn_cfg.get("f_min_hz", 1e3))
                pdn_cfg["f_max_hz"] = float(np.clip(1.05e9 / rise_ns, f_min_eff * 10.0, 5e9))
        if bga_nh is not None:
            bga_nh = float(bga_nh)
            if not np.isfinite(bga_nh) or bga_nh < 0:
                raise ValueError("bga_loop_nh must be non-negative")
        pdn_res = evaluate_pdn_targets(
            board,
            intent,
            bga_loop_nh=bga_nh,
            **_pick(
                pdn_cfg,
                "ripple_pct step_a points f_min_hz f_max_hz mask source_r_ohm source_l_nh",
            ),
        )
        if rise_ns is not None:
            pdn_res["rise_time_ns"] = rise_ns
        if bga_nh is not None:
            pdn_res["bga_loop_nh"] = bga_nh
        return pdn_res
    if action in {"xtalk", "exposure", "hazards", "tradeoff"}:
        from .design_review import study

        return study(board, intent, action, cfg)
    cache = cached = None
    if action in {"channel", "waveform", "netlist"}:
        foil = cfg.get("roughness", "hvlp")
        law = cfg.get("roughness_model", "huray")
        radius, area = roughness_parameters(foil, law, cfg.get("rq_um"))
        copper_model = dict(roughness=foil, roughness_model=law)
        if area is None:
            copper_model["rq_um"] = radius * 1e6
            if cfg.get("rq_um") is not None:
                copper_model["roughness"] = "measured"
        else:
            copper_model.update(radius_um=radius * 1e6, area_ratio=area)
        active = _active_channels.get()
        if active and active[0] is source_board:
            cache = active[1]
            route_key = json.dumps(
                [intent.stackup_preset, get_active_ota_snapshot().sha256, _pick(cfg, _ROUTE_KEYS)],
                sort_keys=True,
            )
            cached = cache.lookup(source_board, route_key)
        if cached is None and action != "netlist":
            _prepare_workers(board, cfg)
    field_backend = cfg.get("backend") or cfg.get("field_backend") or "auto"
    field_resolution = (
        cfg.get("resolution")
        if cfg.get("resolution") is not None
        else cfg.get("field_resolution", 6)
    )
    if not cached:
        report = scan_board_impedance(
            board,
            nets=nets,
            top_n=max(top, len(board.traces), 1),
            include_fab_band=action == "fabband",
            field_backend=field_backend,
            field_resolution=field_resolution,
            **_pick(
                cfg, "tolerance_pct se_target_ohm solver process stackup_preset include_soldermask"
            ),
        )
    study_progress("study_impedance", finish=True)
    if action == "fabband":
        study_progress("study_solve")
        result = report.to_compact_dict(top_n=top)
        checks = report.single_ended_checks + report.diff_pair_checks
        result["fab_band_violations_count"] = sum(
            1 for c in checks if c.fab_band and c.fab_band["status"] != "inside"
        )
        if cfg.get("compare", True):
            result["stackups"] = compare_stackups(
                board, report, cfg.get("tolerance_pct", 10), **cfg.get("process", {})
            )
        if cfg.get("fields") and report.unresolved_sections and not report.single_ended_checks:
            # Preserve the section diagnostic; do not render or score an invented field.
            result["section"] = dict(report.unresolved_sections[0])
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
            try:
                data = solve_cross_section(
                    section,
                    fields=True,
                    backend=field_backend,
                    resolution=field_resolution,
                )
            except NoReferenceGround as exc:
                data = {
                    "available": False,
                    "reason": str(exc),
                    "warnings": ["overlapping_coplanar_pour_omitted"]
                    if section.ignored_overlapping_pour
                    else [],
                }
            result["section"] = dict(net=net, layer=seg.layer, **data)
        return result
    previous = None
    grid = None
    if cache and cfg.get("spectrum") is False:
        grid = json.dumps(_pick(cfg, "points f_max_hz connector_ends ref"), sort_keys=True)
    if cached:
        lanes, skipped, prior_grid, states = cached
        study_progress("study_lanes", "复用走线阻抗与信道路径")
        profiles = [_profile(board, lane.nets[0], cfg) for lane in lanes]
        for row in skipped:
            _profile(board, row["nets"][0], cfg)
        if grid is not None and grid == prior_grid:
            previous = states
    else:
        study_progress("study_lanes", "识别电路拓扑")
        lanes, profiles, skipped = _lanes(board, report, cfg)
    study_progress("study_lanes", finish=True)
    study_progress("study_solve")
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
        metadata += " Copper " + json.dumps(copper_model, sort_keys=True)
        export_opts = _pick(cfg, "version ref connector_ends poles fidelity_budget_db")
        if "ref" not in export_opts and profiles:
            lane_refs = {
                (p.target_zdiff_ohm / 2.0)
                if (len(ln.nets) == 2 and p.target_zdiff_ohm)
                else (p.target_z0_ohm or 50.0)
                for ln, p in zip(lanes, profiles, strict=True)
            }
            if len(lane_refs) == 1:
                export_opts["ref"] = float(next(iter(lane_refs)))
        result = dict(
            copper_model=copper_model,
            skipped=deepcopy(skipped),
            warnings=sorted({w for lane in lanes for w in lane.warnings}),
            **export_bus(
                lanes,
                profiles,
                np.linspace(0, fmax, points),
                metadata,
                surface=surface,
                **export_opts,
            ),
        )
        if cache and not cached and len(lanes) <= 512:
            cache.publish(source_board, route_key, lanes, skipped, None, None)
        return result
    points = cfg.get("points", 1025)
    # 2/4-port complex128 matrices, plus one transfer vector per lane.
    retain = (
        grid is not None
        and isinstance(points, int)
        and 33 <= points <= 4097
        and len(lanes) <= 512
        and len(grid) < 65536
        and sum(17 if len(lane.modes) == 2 or lane.sections is not None else 5 for lane in lanes)
        * points
        * 16
        <= 64 * 1024**2
    )
    if retain:
        states = _solve_channels(lanes, profiles, cfg, previous=previous, keep=True)
        # A caller may mutate public reports. Keep these out of the next edit.
        results = []
        for state in states:
            check_solver_cancelled()
            results.append(deepcopy(state.result))
        skipped_out = deepcopy(skipped)
        cache.publish(source_board, route_key, lanes, skipped, grid, states)
        skipped = skipped_out
    else:
        results = _solve_channels(lanes, profiles, cfg)
        if cache and not cached and len(lanes) <= 512:
            cache.publish(source_board, route_key, lanes, skipped, None, None)
        if cache:
            # A full spectrum can be very large; detach only mutable route evidence.
            skipped = deepcopy(skipped)
            for result in results:
                for name in ("route", "vias", "partner_route"):
                    if name in result:
                        result[name] = deepcopy(result[name])
    mixed = [r["mixed_mode"] for r in results if "mixed_mode" in r]
    receivers = [r["equalization"]["after"] for r in results]
    return dict(
        lanes=results,
        copper_model=copper_model,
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
