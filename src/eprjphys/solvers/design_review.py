"""Shared, board-derived review for the workbench, studies and hardware CI."""

from __future__ import annotations

import math
from collections import defaultdict

import shapely as sh

from eprjphys.core.interface_profiles import PROFILES

from .diff_geometry_rules import (
    SI_DIFF_ASYMMETRIC_FANOUT,
    SI_ESD_BYPASS_TRACE,
    SI_HS_PATH_XTALK,
    SI_PAD_BLOAT_WITHOUT_TAPER,
    SI_PWR_THIN_FEED,
    SI_RETURN_GROUND_CROWDING,
    SI_SAME_NET_REDUNDANT_LOOP,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    SI_XTAL_BODY_KEEPOUT,
    SI_XTAL_PROXIMITY,
    evaluate_diff_geometry_rules,
)
from .impedance import detect_differential_pairs, detect_topology_diff_pairs
from .layout_model import LayoutContext
from .layout_switching import _aggressors, _sensitive
from .si_crosstalk import scan_crosstalk

_EDGE = (
    "rise_ps",
    "threshold_pct",
    "refine",
    "top_n",
    "profile",
    "source_edges_ps",
    "source_swings_mv",
    "source_tones",
    "max_spacing_mm",
    "min_overlap_mm",
    "lossy",
    "loss_tangent",
    "roughness",
    "roughness_model",
    "rq_um",
)


def _number(value, name, *, allow_zero=False):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or (value < 0 if allow_zero else value <= 0)
    ):
        raise ValueError(f"Invalid {name}")
    return value


def validate_review(cfg):
    if not isinstance(cfg, dict):
        raise ValueError("Supply review options as an object")
    if cfg.get("profile") is not None and cfg["profile"] not in PROFILES:
        raise ValueError(f"Unknown interface profile: {cfg['profile']}")
    if cfg.get("solver", "auto") not in ("auto", "formula", "closed_form", "fem", "fvm"):
        raise ValueError("Use auto, formula, fem or fvm for coupling")
    if not isinstance(cfg.get("source_tones", {}), dict):
        raise ValueError("source_tones maps net names to sinusoidal excitation")
    for tone in cfg.get("source_tones", {}).values():
        if not isinstance(tone, dict) or "frequency_hz" not in tone:
            raise ValueError("Missing source tone frequency_hz")
        for key in tone:
            if key not in ("frequency_hz", "voltage_mv_rms", "current_ma_rms"):
                raise ValueError(f"Unknown tone parameter {key}")
            _number(tone[key], key, allow_zero=key != "frequency_hz")
    for k in (
        "radius_mm",
        "width_mm",
        "rise_ps",
        "threshold_pct",
        "max_spacing_mm",
        "min_overlap_mm",
        "v_aggressor_v",
        "xtal_clearance_mm",
    ):
        if k in cfg:
            _number(cfg[k], k, allow_zero=k in ("threshold_pct", "min_overlap_mm"))
    for k in ("source_swings_mv", "source_edges_ps"):
        if k in cfg:
            if not isinstance(cfg[k], dict):
                raise ValueError(f"{k} must map net names to values")
            for x in cfg[k].values():
                _number(x, k)
    for k in ("nets", "sources"):
        if k in cfg and (
            not isinstance(cfg[k], list)
            or not all(isinstance(n, str) and n.strip() for n in cfg[k])
        ):
            raise ValueError(f"{k} must be an array of net names")
    if "refine" in cfg and type(cfg["refine"]) is not bool:
        raise ValueError("refine must be boolean")
    if "top_n" in cfg and (type(cfg["top_n"]) is not int or cfg["top_n"] < 1):
        raise ValueError("top_n must be positive")
    if not isinstance(cfg.get("internal_links", []), list):
        raise ValueError("internal_links must be a list")
    for spec in cfg.get("internal_links", []):
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("pins"), list)
            or len(spec["pins"]) != 2
            or len(set(map(str, spec["pins"]))) != 2
            or not all(isinstance(x, (str, int)) and str(x).strip() for x in spec["pins"])
            or not all(
                isinstance(spec.get(k), str) and spec[k].strip() for k in ("ref", "evidence")
            )
        ):
            raise ValueError(
                "Each confirmed internal link needs ref, two distinct pins and evidence"
            )


def _pair_map(board):
    lines = defaultdict(list)
    for trace in board.traces:
        if trace.net:
            lines[trace.net].append(trace)
    pairs = list(detect_differential_pairs(sorted(lines)))
    taken = {n for _, p, q in pairs for n in (p, q)}
    pairs.extend(detect_topology_diff_pairs(board, lines, taken))
    return {a: b for _, p, q in pairs for a, b in ((p, q), (q, p))}


def _edge_config(cfg, board):
    options = {k: cfg[k] for k in _EDGE if k in cfg}
    if "rise_ps" in cfg.get("profile_overrides", {}):
        options.setdefault("rise_ps", cfg["profile_overrides"]["rise_ps"])
    if "v_aggressor_v" in cfg:
        options["source_swings_mv"] = {
            **{t.net: cfg["v_aggressor_v"] * 1000 for t in board.traces if t.net},
            **cfg.get("source_swings_mv", {}),
        }
    solver = cfg.get("solver", "auto")
    if solver in ("formula", "closed_form"):
        options["refine"] = False
    elif solver in ("fvm", "fem"):
        options.update(backend=solver, refine=True)
    elif solver != "auto":
        raise ValueError("Use auto, formula, fvm or fem for coupling")
    return options


def _proximity(ctx, local, mates, radius):
    # Search all orientations. Short/oblique runs are still visible even when
    # there is no valid parallel coupled-line approximation for them.
    traces = [t for t in ctx.board.traces if t.net and t.net not in ctx.grounds]
    if not local or not traces:
        return []
    lines = sh.linestrings([(t.start_mm, t.end_mm) for t in traces])
    tree = sh.STRtree(lines)
    max_w = max(t.width_mm for t in traces)
    closest = {}
    for i, a in enumerate(traces):
        if a.net not in local:
            continue
        for j in tree.query(lines[i], predicate="dwithin", distance=radius + max_w):
            b = traces[j]
            if b.net in (a.net, mates.get(a.net)):
                continue
            key = (a.net, b.net, a.layer, b.layer)
            gap = max(0, lines[i].distance(lines[j]) - (a.width_mm + b.width_mm) / 2)
            if gap > radius or (key in closest and closest[key]["projected_gap_mm"] <= gap):
                continue
            nearest = sh.shortest_line(lines[i], lines[j])
            closest[key] = dict(
                source=a.net,
                neighbor=b.net,
                layer=a.layer,
                other_layer=b.layer,
                projected_gap_mm=gap,
                xy_mm=list(nearest.coords[0]),
                same_layer=a.layer == b.layer,
                basis="trace_projection",
            )
    return sorted(
        closest.values(),
        key=lambda row: (
            row["projected_gap_mm"],
            row["source"],
            row["neighbor"],
            row["other_layer"],
        ),
    )


def exposure(ctx, cfg):
    board = ctx.board
    mates = _pair_map(board)
    fast = _aggressors(ctx) | set(mates)
    localized = set(ctx.switch)
    devices = []
    for ref, part in ctx.parts.items():
        if part.kind != "clock_source" or (part.placement and part.placement.dnp):
            continue
        nets = sorted({p.net for p in ctx.pad_map[ref] if p.net} - ctx.grounds - ctx.rails)
        localized.update(nets)
        devices.append(dict(ref=ref, kind=_sensitive(ctx, part) or "clock", nets=nets))
    explicit = set(cfg.get("sources", []))
    local = localized | explicit | set(cfg.get("source_tones", {}))
    selected = set(cfg.get("nets", []))
    near = _proximity(ctx, local, mates, cfg.get("radius_mm", 3.0))
    routed = {t.net for t in board.traces if t.net}
    victims = selected if "nets" in cfg else fast | local | {r["neighbor"] for r in near}
    if explicit and "nets" not in cfg:
        victims = routed - ctx.rails - ctx.grounds
    if cfg.get("source_tones") and "nets" not in cfg:
        victims |= routed - ctx.rails - ctx.grounds
    # Include both directions for local oscillator networks. A manual sources
    # filter explicitly selects the driving direction.
    result = scan_crosstalk(
        board,
        sorted(victims),
        extra_mates=mates,
        include_sources=local,
        sources=explicit or None,
        **_edge_config(cfg, board),
    )
    top = cfg.get("top_n", 20)
    result.update(
        devices=devices,
        switch_nets=sorted(ctx.switch),
        pair_count=len(mates) // 2,
        proximity=near[:top],
        proximity_count=len(near),
        proximity_omitted=max(0, len(near) - top),
        unrouted_sources=sorted(local - routed),
        scope_note="线段投影只用于定位。近端与远端响应按弱耦合阶跃估算，未求解的斜交、器件寄生、辐射和振荡器频谱不计为零。",
    )
    return result


def study(board, intent, action, cfg):
    if action == "tradeoff":
        from .section_tradeoff import compare_sections

        return compare_sections(board, cfg)
    validate_review(cfg)
    if action == "xtalk":
        return scan_crosstalk(
            board, cfg.get("nets"), extra_mates=_pair_map(board), **_edge_config(cfg, board)
        )
    ctx = LayoutContext(board, intent)
    if action == "exposure":
        return exposure(ctx, cfg)
    from .copper_review import hazards

    return hazards(ctx, cfg)


def incremental_review(board, intent, cfg, repo, parent, target, settings):
    """Reuse only verified parent evidence if all physical inputs are identical."""
    from eprjphys.core.ir import layout_cache_inputs, solver_cache_inputs
    from eprjphys.core.payload import canonical_digest
    from eprjphys.vcs.report_queries import read_gate

    key = canonical_digest(
        [
            1,
            settings,
            cfg,
            intent,
            solver_cache_inputs(board),
            layout_cache_inputs(board),
            board.traces,
            board.pads,
            board.vias,
            board.polygons,
            board.outline,
            board.net_classes,
            board.nets,
            board.keepouts,
            board.stackup_preset,
        ],
        length=64,
    )
    if parent and repo and settings:
        try:
            last = read_gate(
                "scorecard", dict(repo_root=str(repo.root_dir), commit_id=parent, target=target)
            )
        except ValueError:
            last = {}
        previous = last.get("design_review") or {}
        if (
            last.get("source_integrity_verified")
            and previous.get("input_digest") == key
            and last.get("settings_blob") == settings
        ):
            return dict(previous, reused_parent=True)
    return dict(review_board(board, intent, cfg), input_digest=key, reused_parent=False)


def _routing_metrics(board):
    # Count transitions only on simple degree-two joins. A T-junction is a
    # branch, not a turn or an implied length-matching opportunity.
    mates = _pair_map(board)
    joints = defaultdict(list)
    lengths = defaultdict(float)
    area = 0.0
    for t in board.traces:
        if t.net not in mates:
            continue
        length = math.dist(t.start_mm, t.end_mm)
        if not length:
            continue
        lengths[t.net] += length
        area += length * t.width_mm
        for a, b in ((t.start_mm, t.end_mm), (t.end_mm, t.start_mm)):
            joints[t.net, t.layer, tuple(a)].append(
                (t.width_mm, math.atan2(b[1] - a[1], b[0] - a[0]))
            )
    changes = turns = 0
    for joint in joints.values():
        if len(joint) == 2:
            (w, a), (v, b) = joint
            changes += int(abs(w - v) > 1e-5)
            turns += int(abs(math.sin(a - b)) > 1e-4)
    return dict(
        pair_turns=turns,
        pair_width_changes=changes,
        pair_trace_area_mm2=round(area, 4),
        pair_length_mm=round(sum(lengths.values()), 4),
        pair_count=len(mates) // 2,
    )


def review_board(board, intent, cfg):
    # Fast checkpoints keep formula screening separate from optional FEM studies.
    from .copper_review import hazards

    validate_review(cfg)
    ctx = LayoutContext(board, intent)
    opts = {"refine": False, "top_n": 5, **cfg}
    signal = exposure(ctx, opts)
    copper = hazards(ctx, opts)
    diff_geo = evaluate_diff_geometry_rules(
        board,
        xtal_clearance_mm=cfg.get("xtal_clearance_mm", 1.5),
    )
    metrics = dict(
        xtalk_warnings=signal["warning_count"],
        coupling_sections=signal["count"],
        diff_geometry_warnings=diff_geo.warning_count,
        diff_geometry_errors=diff_geo.error_count,
        diff_geometry_blocking=diff_geo.blocking_count,
        diff_asymmetric_fanout_findings=diff_geo.counts_by_rule[SI_DIFF_ASYMMETRIC_FANOUT],
        xtal_proximity_errors=diff_geo.counts_by_rule[SI_XTAL_PROXIMITY],
        xtal_body_keepout_errors=diff_geo.counts_by_rule[SI_XTAL_BODY_KEEPOUT],
        esd_bypass_errors=diff_geo.counts_by_rule[SI_ESD_BYPASS_TRACE],
        pwr_thin_feed_warnings=diff_geo.counts_by_rule[SI_PWR_THIN_FEED],
        right_or_acute_angle_findings=diff_geo.counts_by_rule[SI_TRACE_RIGHT_OR_ACUTE_ANGLE],
        redundant_loop_findings=diff_geo.counts_by_rule[SI_SAME_NET_REDUNDANT_LOOP],
        pad_bloat_warnings=diff_geo.counts_by_rule[SI_PAD_BLOAT_WITHOUT_TAPER],
        return_ground_crowding_warnings=diff_geo.counts_by_rule[SI_RETURN_GROUND_CROWDING],
        hs_path_xtalk_errors=diff_geo.counts_by_rule[SI_HS_PATH_XTALK],
        flow_through_esd_pairs=len(diff_geo.esd_pin_pairs),
        **_routing_metrics(board),
        **copper["counts"],
    )
    if signal["count"]:
        metrics.update(max_next_pct=signal["max_next_pct"], max_fext_pct=signal["max_fext_pct"])
    return dict(
        scope="advisory",
        metrics=metrics,
        tone_coverage=signal["tone_coverage"],
        conditions=signal["assumptions"],
        incomplete=bool(
            signal["unrouted_sources"]
            or any(not n for n in signal["tone_coverage"].values())
            or any(e["source"] == "fallback" for e in signal["edges"].values())
            or signal["coverage"]["missing_nets"]
            or copper["unresolved"]
            or not signal["count"]
        ),
        unverified_sources=signal["unrouted_sources"],
        fallback_edges=sorted(n for n, v in signal["edges"].items() if v["source"] == "fallback"),
        coupling=signal["segments"][:3],
        proximity=signal["proximity"][:3],
        copper=copper["findings"][:3],
        links=copper["links"][:3],
        diff_geometry=diff_geo.to_dict(),
    )
