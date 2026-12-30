"""Bounded differential route search. All candidates start from the same board snapshot."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from shapely import STRtree
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.impedance import (
    resolve_layer_transmission_geometry as _resolve_layer_transmission_geometry,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

from .anchor_geometry import (
    _compute_diff_impedance,
    _grid_dimension,
    _is_repourable_gnd_polygon,
    _solve_diff_width,
)
from .corridor import Scene
from .virtual_apply import apply_patches_to_geometry

if TYPE_CHECKING:
    from .anchor_router import AnchorRouteConfig, AnchorRoutePlan, SpanReport, SpanSpec

Circle = tuple[float, float, float]


@dataclass(frozen=True)
class _Candidate:
    spans: tuple[SpanSpec, ...]
    alternate: frozenset[str] = frozenset()
    avoid: tuple[tuple[str, tuple[Circle, ...]], ...] = ()


def _limits(board: BoardGeometry) -> tuple[float, float]:
    rules = board.design_rules
    return (
        (float(rules.min_trace_width_mm or 0.127), float(rules.min_clearance_mm or 0.127))
        if rules
        else (0.127, 0.127)
    )


def _sections(
    board: BoardGeometry, span: SpanSpec, report: SpanReport, tolerance: float
) -> list[tuple[float, float]]:
    """Solve widths at several spacings. Explicit geometry is a hard constraint."""
    c = span.constraints
    target = report.target_impedance_ohm
    if not target or not report.gap_mm:
        return []
    min_w, min_gap = _limits(board)
    geom = _resolve_layer_transmission_geometry(board, report.layer)
    gaps = (
        [c.gap_mm] if c.gap_mm else [min_gap, report.gap_mm, 0.15, 0.18, 0.20, 0.25, 0.30, 0.4, 0.5]
    )
    if c.width_mm and c.gap_mm is None:
        # Spacing is monotone increasing at a fixed width. Resolve a fine gap for
        # tight tolerance bands instead of trusting the coarse manufacturing grid.
        lo, hi = min_gap, max(min_gap, 1.5)
        for _ in range(24):
            mid = (lo + hi) / 2
            z = _compute_diff_impedance(geom, c.width_mm, mid, c.coplanar_gap_mm)
            if z is None:
                break
            if z < target:
                lo = mid
            else:
                hi = mid
        gaps.append(round(hi, 4))
    pool: dict[tuple[float, float], float] = {}
    for gap in sorted(set(gaps)):
        if gap < min_gap:
            continue
        gap = _grid_dimension(gap, min_gap)
        if c.width_mm is not None:
            widths = [c.width_mm]
        else:
            # Sample both the center and the narrow edge of the allowed impedance band.
            widths = [min_w, report.width_mm]
            for delta in (0.0, 0.5, 0.96, -0.5):
                w = _solve_diff_width(
                    geom, target * (1 + tolerance * delta), gap, c.coplanar_gap_mm
                )
                if w is not None:
                    widths.append(w)
        for raw in widths:
            w = _grid_dimension(raw, min_w)
            if raw < min_w or w < min_w:
                continue
            z = _compute_diff_impedance(geom, w, gap, c.coplanar_gap_mm)
            if z is None or abs(z - target) > target * tolerance:
                continue
            pool[w, gap] = abs(z - target) / target
    # Interleave minimum envelope with minimum impedance error, without duplicates.
    compact = sorted(pool, key=lambda x: (2 * x[0] + x[1], pool[x]))
    nominal = sorted(pool, key=lambda x: (pool[x], 2 * x[0] + x[1]))
    if c.width_mm:
        return nominal
    return list(dict.fromkeys(item for row in zip(compact, nominal, strict=True) for item in row))


def _pad_coverage(board: BoardGeometry, nets: set[str]) -> dict[str, Any]:
    """Report every pad island on the proposed pair, including unrequested branches."""
    from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads

    # A future repour, internal device continuity or waived ESD gap cannot establish
    # a connected PCB trace tree. Keep those as separate groups for review.
    physical = [p for p in layout_pads(board) if p.net in nets]
    copper = CopperAtlas(replace(board, polygons=[]), physical)
    results = []
    for net in sorted(nets):
        pads = [p for p in board.pads if p.net == net]
        counts = Counter(f"{p.refdes}.{p.pin}" for p in pads)
        islands = copper._net_pad_components(net)
        groups = defaultdict(list)
        unresolved = []
        for pad in pads:
            name = f"{pad.refdes}.{pad.pin}"
            if pad not in islands or counts[name] > 1 or not pad.pin or not pad.refdes:
                unresolved.append(name)
            else:
                groups[islands[pad]].append(name)
        ordered = sorted((sorted(g) for g in groups.values()), key=lambda g: (-len(g), g))
        status = "split" if len(ordered) > 1 else "connected"
        if unresolved or len(pads) < 2:
            status = "unchecked"
        results.append(
            dict(
                net=net,
                status=status,
                pad_count=len(pads),
                group_count=len(groups),
                groups=[g[:16] for g in ordered[:8]],
                unresolved=sorted(unresolved)[:16],
                omitted_count=len(pads)
                - sum(min(16, len(g)) for g in ordered[:8])
                - min(16, len(unresolved)),
            )
        )
    return dict(
        nets=results,
        scope="Virtual pair pads, tracks and barrels only. Excludes pours and device internals.",
    )


def _validate_copper(
    board: BoardGeometry,
    config: AnchorRouteConfig,
    plan: AnchorRoutePlan,
    *,
    coverage: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Replay emitted patches, including fanout joins, tuned traces and layer changes."""
    patched, summary = apply_patches_to_geometry(board, plan.patches)
    if summary.skipped_patches:
        return [
            {
                "blocking": True,
                "severity": "error",
                "rule_id": "PAIR_PATCH_SKIPPED",
                "message": str(summary.skipped_patches),
            }
        ]
    min_w, gap = _limits(board)
    # Ground pours are rebuilt by the panel. Retain fixed GND traces, pads and vias.
    patched.polygons = [p for p in patched.polygons if not _is_repourable_gnd_polygon(board, p.net)]
    scene = Scene(
        patched,
        params={
            "clearances_mm": {
                "clearance_mm": gap,
                "min_trace_width_mm": min_w,
                "board_edge_clearance_mm": getattr(board.design_rules, "edge_clearance_mm", None)
                or 0.25,
            }
        },
    )
    spacing: dict[str, float] = {}
    partners: dict[str, str] = {}
    for spec, rep in zip(config.spans, plan.spans, strict=True):
        if rep.differential:
            for net, other in zip(rep.nets, reversed(rep.nets), strict=True):
                partners[net] = other
                spacing[net] = max(spacing.get(net, gap), spec.constraints.clearance_mm or gap)
    contacts = set()
    old = Counter(board.traces)
    # Test only retained copper. Replacements may legitimately reuse a removed span.
    retained: dict[tuple[str, str], list[LineString]] = {}
    for segment in old.keys() & set(patched.traces):
        if segment.net in spacing:
            retained.setdefault((segment.net, segment.layer), []).append(
                LineString((segment.start_mm, segment.end_mm))
            )
    existing = {key: STRtree(lines) for key, lines in retained.items()}
    rays: dict[tuple[str, str, float, float], list[tuple[float, float]]] = {}
    problems: dict[tuple[str, str, str], dict[str, Any]] = {}

    def inspect(net, layer, shape, radius):
        window = scene.window(net, layer, shape, radius + spacing[net])
        if window.edge is not None and (
            not window.edge.covers(shape)
            or shape.distance(window.edge.boundary) < radius + scene.limits.edge - 1e-5
        ):
            problems[net, layer, "edge"] = {
                "blocking": True,
                "severity": "error",
                "rule_id": "PAIR_EDGE",
                "net": net,
                "layer": layer,
                "message": "New copper exceeds board edge clearance.",
            }
        for feat, reach in window.obstacles:
            limit = reach - feat.radius
            if feat.kind == "keepout":
                limit = 0.0
            elif feat.net != partners[net]:
                limit = max(limit, spacing[net])
            distance = shape.distance(feat.shape) - feat.radius - radius
            # Two independently rounded 0.0001 mm vertices.
            if distance >= limit - 0.00015:
                continue
            key = (net, layer, feat.net)
            if key in problems and problems[key]["measured"] <= distance:
                continue
            pt = nearest_points(shape, feat.shape)[1]
            problems[key] = {
                "blocking": True,
                "severity": "error",
                "rule_id": "PAIR_CLEARANCE",
                "net": net,
                "nets": [net, feat.net],
                "layer": layer,
                "at_mm": [round(pt.x, 4), round(pt.y, 4)],
                "limit": limit,
                "measured": round(distance, 5),
                "unit": "mm",
                "message": f"{net} too close to {feat.net or feat.kind} on {layer}.",
            }

    for trace in patched.traces:
        if trace.net not in spacing:
            continue
        if old[trace]:
            old[trace] -= 1
            continue
        # Two outward rays pointing in the same direction overlap, even on a very
        # short connector tail. Opposite rays are a legal straight continuation.
        for point, other in ((trace.start_mm, trace.end_mm), (trace.end_mm, trace.start_mm)):
            key = (trace.net, trace.layer, round(point[0], 4), round(point[1], 4))
            contacts.add(key)
            dx, dy = other[0] - point[0], other[1] - point[1]
            neighbors = rays.setdefault(key, [])
            if any(
                dx * x + dy * y > 0
                and abs(dx * y - dy * x) <= 1e-6 * math.hypot(dx, dy) * math.hypot(x, y)
                for x, y in neighbors
            ):
                problems[trace.net, trace.layer, "backtrack"] = {
                    "blocking": True,
                    "severity": "error",
                    "rule_id": "PAIR_BACKTRACK",
                    "net": trace.net,
                    "layer": trace.layer,
                    "at_mm": list(point),
                    "message": "New segments fold back over the same copper.",
                }
            neighbors.append((dx, dy))
        line = LineString((trace.start_mm, trace.end_mm))
        index = existing.get((trace.net, trace.layer))
        if index is not None and any(
            line.intersection(index.geometries[i]).length > 1e-6 for i in index.query(line)
        ):
            problems[trace.net, trace.layer, "duplicate"] = {
                "blocking": True,
                "severity": "error",
                "rule_id": "PAIR_EXISTING_COPPER",
                "net": trace.net,
                "layer": trace.layer,
                "at_mm": list(trace.start_mm),
                "message": "The planned trace overlaps retained same-net copper.",
            }
        inspect(trace.net, trace.layer, line, trace.width_mm / 2)
    for via in patched.vias:
        if via.net not in spacing or via in board.vias:
            continue
        for layer in (via.start_layer, via.end_layer):
            if (via.net, layer, round(via.x_mm, 4), round(via.y_mm, 4)) not in contacts:
                problems[via.net, layer, "via_landing"] = {
                    "blocking": True,
                    "severity": "error",
                    "rule_id": "PAIR_VIA_LANDING",
                    "net": via.net,
                    "layer": layer,
                    "at_mm": [via.x_mm, via.y_mm],
                    "message": f"Missing center landing for {via.net} on {layer}.",
                }
        layers = scene.layers
        if via.start_layer in layers and via.end_layer in layers:
            first, last = sorted([layers.index(via.start_layer), layers.index(via.end_layer)])
            layers = layers[first : last + 1]
        for layer in layers:
            inspect(via.net, layer, Point(via.x_mm, via.y_mm), via.pad_mm / 2)
    if not problems and spacing and coverage is not None:
        coverage.update(_pad_coverage(patched, set(spacing)))
    return list(problems.values())


def _check(
    board: BoardGeometry,
    config: AnchorRouteConfig,
    plan: AnchorRoutePlan,
    coverage: dict[str, Any],
) -> list[dict[str, Any]]:
    problems = [f for f in plan.rule_check_findings if f.get("blocking")]
    min_w, min_gap = _limits(board)
    anchors = {a.node_id: a for a in config.anchors}
    for spec, s in zip(config.spans, plan.spans, strict=True):
        if not s.differential:
            continue
        info = {"span_id": s.span_id, "nets": list(s.nets), "blocking": True, "severity": "error"}
        if s.polarity_crossover:
            problems.append(
                {
                    **info,
                    "rule_id": "PAIR_CROSSOVER",
                    "message": "P/N side inversion. Check pad order and layer transitions.",
                }
            )
        if s.gap_mm is None:
            continue
        if (
            s.width_mm < min_w
            or s.gap_mm < min_gap
            or (spec.constraints.width_mm is not None and spec.constraints.width_mm < min_w)
            or (spec.constraints.gap_mm is not None and spec.constraints.gap_mm < min_gap)
        ):
            problems.append(
                {
                    **info,
                    "rule_id": "PAIR_FAB_LIMIT",
                    "message": f"Minimum W/S is {min_w}/{min_gap} mm.",
                }
            )
        layers = dict.fromkeys(
            [s.layer]
            + [
                anchors[a].via_to_layer
                for a in spec.via_anchors
                if anchors[a].kind == "via_pair" and anchors[a].via_to_layer
            ]
        )
        target = s.target_impedance_ohm
        for layer in layers:
            assert layer is not None
            z = _compute_diff_impedance(
                _resolve_layer_transmission_geometry(board, layer),
                s.width_mm,
                s.gap_mm,
                spec.constraints.coplanar_gap_mm,
            )
            if (
                not target
                or z is None
                or abs(z - target) > target * config.impedance_tolerance_pct / 100
            ):
                problems.append(
                    {
                        **info,
                        "rule_id": "PAIR_IMPEDANCE",
                        "layer": layer,
                        "measured": z,
                        "target_ohm": target,
                        "unit": "ohm",
                        "message": (
                            f"{s.span_id} on {layer}: Zdiff outside {target} ohm "
                            f"+/- {config.impedance_tolerance_pct}%."
                        ),
                    }
                )
    tuning = plan.meander_plan or {}
    for entry in tuning.get("pairs", [tuning]):
        if entry and (
            entry.get("status") not in ("planned", "already_matched")
            or not entry.get("rule_check_passed", True)
        ):
            problems.append(
                {
                    "rule_id": "PAIR_TUNING",
                    "blocking": True,
                    "severity": "error",
                    "nets": entry.get("target_nets", []),
                    "message": entry.get("blocked_reason") or "Length matching failed.",
                }
            )
    if plan.status == "planned" and not problems:
        problems.extend(_validate_copper(board, config, plan, coverage=coverage))
    return problems


def _avoidance(problems: list[dict[str, Any]], span: SpanReport) -> tuple[Circle, ...]:
    """Feed nearby SI violations back to the centerline solver, never move real pads."""
    circles = []
    for f in problems:
        if f["rule_id"] not in (
            "SI_HS_PATH_XTALK",
            "SI_XTAL_PROXIMITY",
            "SI_RETURN_GROUND_CROWDING",
            "PAIR_CLEARANCE",
        ):
            continue
        if f.get("net") and f["net"] not in span.nets:
            continue
        at = f.get("at_mm")
        if not at and f.get("start_mm") and f.get("end_mm"):
            at = [(a + b) / 2 for a, b in zip(f["start_mm"], f["end_mm"], strict=True)]
        if not at:
            continue
        deficit = (f.get("limit") or 0) - (f.get("measured") or 0) if f.get("unit") == "mm" else 0
        circles.append((float(at[0]), float(at[1]), round(max(0.2, deficit + 0.15), 4)))
    return tuple(dict.fromkeys(circles))[:6]


def _next_candidates(
    board: BoardGeometry,
    config: AnchorRouteConfig,
    plan: AnchorRoutePlan,
    problems: list[dict[str, Any]],
) -> list[_Candidate]:
    """Build a joint search rather than a Cartesian product over spans."""
    nets = {n for f in problems for n in [f.get("net"), *(f.get("nets") or ())] if n}
    affected = {
        s.span_id
        for s in plan.spans
        if s.differential
        and (
            s.status == "blocked"
            or (not nets and not plan.bottleneck_gradients)
            or nets.intersection(s.nets)
        )
    }
    alternate = frozenset(affected)
    avoid = tuple(
        (s.span_id, cs)
        for s in plan.spans
        if s.span_id in affected and (cs := _avoidance(problems, s))
    )
    options = {}
    for spec, rep in zip(config.spans, plan.spans, strict=True):
        if spec.span_id in affected:
            sections = _sections(board, spec, rep, config.impedance_tolerance_pct / 100)
            throat = next(
                (g.throat_width_mm for g in plan.bottleneck_gradients if g.span_id == spec.span_id),
                None,
            )
            if throat is not None:
                sections = [
                    pair
                    for pair in sections
                    if 2 * pair[0] + pair[1] < 2 * rep.width_mm + rep.gap_mm
                ]
                # Prefer the closest nominal section that fits the observed bottleneck.
                geom = _resolve_layer_transmission_geometry(board, rep.layer)

                def cost(pair, geom=geom, spec=spec, rep=rep):
                    z = _compute_diff_impedance(geom, *pair, spec.constraints.coplanar_gap_mm)
                    return abs((z or 0) - (rep.target_impedance_ohm or 0))

                fits = sorted(
                    (pair for pair in sections if 2 * pair[0] + pair[1] <= throat), key=cost
                )
                sections = list(dict.fromkeys(fits + sections))
            options[spec.span_id] = [
                pair for pair in sections if pair != (rep.width_mm, rep.gap_mm)
            ]
    proposals = []
    geometry_only = bool(problems) and all(
        f["rule_id"] in {"PAIR_IMPEDANCE", "PAIR_FAB_LIMIT"} for f in problems
    )
    if avoid:
        proposals.append(_Candidate(config.spans, avoid=avoid))
        proposals.append(_Candidate(config.spans, alternate, avoid))
    elif not plan.bottleneck_gradients and not geometry_only:
        proposals.append(_Candidate(config.spans, alternate))
    for i in range(max(map(len, options.values()), default=0)):
        spans = []
        for s in config.spans:
            choices = options.get(s.span_id)
            if choices:
                width, gap = choices[i % len(choices)]
                s = replace(s, constraints=replace(s.constraints, width_mm=width, gap_mm=gap))
            spans.append(s)
        proposals.append(_Candidate(tuple(spans)))
        if not plan.bottleneck_gradients and not geometry_only:
            proposals.append(_Candidate(tuple(spans), alternate, avoid))
    return proposals


def _advice(plan: AnchorRoutePlan, issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    advice = []
    for g in plan.bottleneck_gradients:
        advice.append(
            {
                "span_id": g.span_id,
                "action": "open_corridor",
                "at_mm": list(g.at_mm),
                "additional_width_mm": round(
                    max(0.0, g.required_envelope_mm - g.throat_width_mm), 4
                ),
                "suggested_anchor_shift_mm": list(g.suggested_anchor_shift_mm),
                "obstacles": [f["label"] for f in g.blocking_features],
            }
        )
    for f in issues:
        action = {
            "PAIR_IMPEDANCE": "review_stackup_or_fixed_section",
            "PAIR_VIA_LANDING": "increase_straight_length_at_via_pair",
            "PAIR_CLEARANCE": "separate_conflicting_copper",
            "PAIR_BACKTRACK": "increase_straight_length_at_fanout",
            "PAIR_EXISTING_COPPER": "read_back_existing_routes_before_replanning",
            "PAIR_TUNING": "reserve_a_longer_straight_for_tuning",
            "PAIR_FAB_LIMIT": "review_fixed_dimensions",
            "PAIR_CROSSOVER": "check_pin_order_or_layer_transition",
            "SI_HS_PATH_XTALK": "separate_high_speed_fanout",
            "SI_XTAL_PROXIMITY": "move_crystal_or_change_corridor",
        }.get(f["rule_id"], "review_routing_constraints")
        row = {
            "action": action,
            **{k: f[k] for k in ("span_id", "refdes", "at_mm", "rule_id", "net") if f.get(k)},
        }
        if f["rule_id"] == "SI_XTAL_PROXIMITY":
            source = f.get("details") or {}
            if source.get("source_kind") == "xtal_pad":
                row.update(
                    action="check_oscillator_pin_and_escape",
                    source_pin=source.get("source_pin"),
                    source_net=source.get("source_net"),
                )
            elif source.get("source_kind") == "xtal_net":
                row.update(action="separate_oscillator_trace", source_net=source.get("source_net"))
        if f.get("unit") == "mm" and f.get("limit") is not None and f.get("measured") is not None:
            row["deficit_mm"] = round(max(0.0, f["limit"] - f["measured"]), 4)
        if row not in advice:
            advice.append(row)
    if not advice:
        advice.append({"action": "verify_endpoints_and_anchors", "reason": plan.blocked_reason})
    return advice[:8]


def search_routes(
    board: BoardGeometry,
    config: AnchorRouteConfig,
    plan_once: Callable[
        [BoardGeometry, AnchorRouteConfig, frozenset[str], dict[str, tuple[Circle, ...]]],
        AnchorRoutePlan,
    ],
) -> AnchorRoutePlan:
    pending = [_Candidate(config.spans)]
    seen: set[_Candidate] = set()
    history = []
    failures: Counter[str] = Counter()
    best: AnchorRoutePlan | None = None
    best_score = (math.inf, math.inf, math.inf)
    best_issues: list[dict[str, Any]] = []
    best_index = 0
    stale = 0
    stop = "candidates_exhausted"
    while pending:
        candidate = pending.pop(0)
        if candidate in seen:
            continue
        seen.add(candidate)
        check_solver_cancelled()
        cfg = replace(config, spans=candidate.spans)
        plan = plan_once(board, cfg, candidate.alternate, dict(candidate.avoid))
        if not any(s.differential for s in plan.spans) and not (
            cfg.pair or any(s.pair for s in cfg.spans)
        ):
            return plan
        coverage: dict[str, Any] = {}
        problems = _check(board, cfg, plan, coverage)
        errors = sorted(set(f["rule_id"] for f in problems))
        missing = sum(s.status != "routed" for s in plan.spans)
        if missing:
            errors.append("CORRIDOR" if plan.bottleneck_gradients else "ENDPOINT")
        failures.update(errors)
        history.append(
            {
                "index": len(seen),
                "alternate": sorted(candidate.alternate),
                "avoid": bool(candidate.avoid),
                "rejected_by": errors,
                "sections_mm": [
                    [s.span_id, s.width_mm, s.gap_mm] for s in plan.spans if s.differential
                ],
            }
        )
        valid = plan.status == "planned" and plan.rule_check_passed and not problems
        deficit = sum(
            max(0, g.required_envelope_mm - g.throat_width_mm) for g in plan.bottleneck_gradients
        )
        score = (missing, len(problems), round(deficit, 4))
        if best is None or score < best_score or valid:
            best, best_issues, best_score, best_index = plan, problems, score, len(seen)
            stale = 0
        else:
            stale += 1
        if valid:
            stop = "feasible"
            break
        if any(
            s.status == "blocked"
            and not any(g.span_id == s.span_id for g in plan.bottleneck_gradients)
            for s in plan.spans
        ):
            stop = "invalid_endpoint_or_anchor"
            break
        if "PAIR_EXISTING_COPPER" in errors:
            stop = "existing_route_conflict"
            break
        if "PAIR_PATCH_SKIPPED" in errors:
            stop = "invalid_patch"
            break
        if "PAIR_CROSSOVER" in errors:
            stop = "polarity_conflict"
            break
        if stale >= 4:
            stop = "no_improvement"
            break
        if len(seen) == config.search_budget:
            stop = "budget_exhausted"
            break
        if len(seen) == 1:
            pending.extend(_next_candidates(board, config, plan, problems))
        elif problems and not candidate.avoid and not any(c.avoid for c in pending):
            # A changed section can expose a different obstacle. Replan around its location.
            avoid = tuple(
                (s.span_id, cs)
                for s in plan.spans
                if s.differential and (cs := _avoidance(problems, s))
            )
            if avoid:
                pending.insert(0, replace(candidate, avoid=avoid))
    assert best is not None
    success = stop == "feasible"
    summary = {
        "attempts": len(seen),
        "budget": config.search_budget,
        "stop_reason": stop,
        "impedance_tolerance_pct": config.impedance_tolerance_pct,
        "model": "stackup_formula",
        "selected_attempt": best_index if success else None,
        "diagnostic_attempt": best_index,
        "rejections": dict(failures),
        "history": history,
        "next_action": "review_plan" if success else "change_inputs_before_retry",
    }
    if success:
        if coverage:
            summary["pad_coverage"] = coverage
        return replace(best, search=summary)
    summary["recommendations"] = _advice(best, best_issues)
    reason = (
        best.blocked_reason or "; ".join(dict.fromkeys(f["rule_id"] for f in best_issues)) or stop
    )
    findings = [
        *best.rule_check_findings,
        *(f for f in best_issues if f not in best.rule_check_findings),
    ]
    # Rejected previews must never mint patch handles, even for partial routes.
    return replace(
        best,
        status="blocked",
        blocked_reason=reason,
        rule_check_passed=False,
        rule_check_findings=tuple(findings),
        search=summary,
        patches=(),
        meander_plan=None,
        diff_pairs=(),
        equal_groups=(),
    )
