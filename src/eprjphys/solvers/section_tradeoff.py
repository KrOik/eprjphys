"""Batch a constrained preview at a measured differential cross-section."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace

from shapely import LineString, Point

from .impedance import _resolve_layer_transmission_geometry, infer_target_diff_impedance_ohm
from .progressive_hooks import check_solver_cancelled
from .si_crosstalk import _overlap
from .xs_field_2d import extract_cross_section, solve_cross_section


def _number(value, name, *, allow_zero=False):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or (value < 0 if allow_zero else value <= 0)
    ):
        raise ValueError(f"Invalid {name}")
    return float(value)


def _section(board, pair):
    best = None
    for a in board.traces_on_net(pair[0]):
        for b in board.traces_on_net(pair[1]):
            if a.layer != b.layer:
                continue
            match = _overlap(a, b)
            if match and match[1] > 0 and (not best or match[0] > best[0]):
                best = (*match, a, b)
    if not best:
        raise ValueError("Pair has no parallel non-touching section on a shared layer")
    length, gap, start, end, a, b = best
    # Field extraction places the other conductor along the positive normal.
    dx, dy = end[0] - start[0], end[1] - start[1]
    if dx * (b.start_mm[1] - start[1]) - dy * (b.start_mm[0] - start[0]) < 0:
        start, end = end, start
    cut = replace(a, start_mm=tuple(start), end_mm=tuple(end))
    return cut, b, gap, length


def _dominates(x, y):
    keys = ("error_ohm", "span_mm", "change_mm", "tolerance_error_ohm")
    return all(x[k] <= y[k] + 1e-8 for k in keys) and any(x[k] < y[k] - 1e-8 for k in keys)


def compare_sections(board, cfg):
    pair = cfg.get("pair", cfg.get("nets"))
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or pair[0] == pair[1]
        or not all(isinstance(n, str) and n for n in pair)
    ):
        raise ValueError("Specify two distinct routed nets as pair")
    candidates = cfg.get("candidates", [])
    if not isinstance(candidates, list) or len(candidates) > 512:
        raise ValueError("Supply up to 512 width_mm/gap_mm candidates")
    a, b, gap, length = _section(board, pair)
    geom = _resolve_layer_transmission_geometry(board, a.layer)
    solver = cfg.get("solver", "formula")
    if solver not in ("formula", "field_2d"):
        raise ValueError("solver must be formula or field_2d")
    cls = board.net_class(pair[0]) or board.net_class(pair[1])
    target = _number(
        cfg.get(
            "target_ohm",
            getattr(cls, "target_zdiff_ohm", None)
            or infer_target_diff_impedance_ohm("", *pair, board=board),
        ),
        "target_ohm",
    )
    margin = _number(cfg.get("etch_delta_mm", 0), "etch_delta_mm", allow_zero=True)
    min_gap = _number(cfg.get("min_gap_mm", 0), "min_gap_mm", allow_zero=True)
    min_width = _number(cfg.get("min_width_mm", 0), "min_width_mm", allow_zero=True)
    cap = _number(cfg["max_span_mm"], "max_span_mm") if "max_span_mm" in cfg else None
    ref = extract_cross_section(board, a, geom, gap, b.width_mm)
    # A geometry-only preview can lack routed planes. Use the nominal stack
    # for this comparison only, and disclose the assumption in the report.
    assumed_reference = (
        solver == "field_2d"
        and ref.absent_lower_reference
        and ref.absent_upper_reference
        and not ref.coplanar_mm
    )
    if assumed_reference:
        ref = replace(ref, absent_lower_reference=False, absent_upper_reference=False)
    center = (gap + (a.width_mm + b.width_mm) / 2) / 2
    midpoint = LineString([a.start_mm, a.end_mm]).interpolate(0.5, normalized=True)
    dx, dy = a.end_mm[0] - a.start_mm[0], a.end_mm[1] - a.start_mm[1]
    origin = Point(midpoint.x - dy * center / length, midpoint.y + dx * center / length)
    obstacles = [
        (LineString([t.start_mm, t.end_mm]).distance(origin) - t.width_mm / 2, t.net)
        for t in board.traces
        if t.layer == a.layer and t.net not in pair and t.net
    ]
    nearest = min(obstacles, default=None)
    cache = {}

    def evaluate(w, s, other):
        key = (w, s, other)
        if key not in cache:
            shift = (s + (w + other) / 2) / 2 - center

            def move(intervals):
                return tuple((x + shift, y + shift) for x, y in intervals)

            xs = replace(
                ref,
                width_mm=w,
                gap_mm=s,
                partner_width_mm=other,
                coplanar_mm=move(ref.coplanar_mm),
                slots_mm=move(ref.slots_mm),
                upper_slots_mm=move(ref.upper_slots_mm),
            )
            if any(
                lo < right and hi > left
                for lo, hi in xs.coplanar_mm
                for left, right, _ in xs.conductors()
            ):
                raise ArithmeticError("frozen_reference_overlap")
            if solver == "field_2d":
                cache[key] = solve_cross_section(xs, resolution=5)["z_diff_ohm"]
            else:
                cache[key] = geom.coupled((w + other) / 2, s)[2]
        return cache[key]

    def row(w, s, other):
        z = evaluate(w, s, other)
        span = w + other + s
        worst = abs(z - target)
        if margin and min(w, s, other) > margin:
            worst = max(
                worst, *(abs(evaluate(w + t, s - t, other + t) - target) for t in (-margin, margin))
            )
        return dict(
            width_mm=w,
            partner_width_mm=other,
            gap_mm=s,
            span_mm=span,
            z_diff_ohm=z,
            error_ohm=abs(z - target),
            tolerance_error_ohm=worst,
            change_mm=abs(s - gap) + abs(w - a.width_mm) + abs(other - b.width_mm),
            adjacent_gap_bound_mm=nearest[0] - span / 2 if nearest else None,
        )

    base = row(a.width_mm, gap, b.width_mm)
    if min(a.width_mm, gap, b.width_mm) <= margin:
        raise ValueError("Etch range collapses the baseline section")
    rows = [base]
    seen = {(a.width_mm, gap)} if a.width_mm == b.width_mm else set()
    rejected = Counter()
    for idx, candidate in enumerate(candidates):
        check_solver_cancelled()
        if not isinstance(candidate, dict):
            raise ValueError("Each candidate needs width_mm and gap_mm")
        w = _number(candidate.get("width_mm"), "width_mm")
        s = _number(candidate.get("gap_mm"), "gap_mm")
        if (w, s) in seen:
            rejected["duplicate"] += 1
            continue
        seen.add((w, s))
        if min(w, s) <= margin or w - margin < min_width or s - margin < min_gap:
            rejected["process"] += 1
            continue
        if cap and 2 * w + s + margin > cap:
            rejected["span"] += 1
            continue
        if nearest and nearest[0] - (2 * w + s + margin) / 2 < min_gap:
            rejected["adjacent_trace_bound"] += 1
            continue
        try:
            rows.append(dict(row(w, s, w), index=idx))
        except ArithmeticError as exc:
            rejected[str(exc)] += 1
    for candidate in rows:
        candidate["dominated"] = any(_dominates(other, candidate) for other in rows)
    valid = sorted(rows[1:], key=lambda r: (r["dominated"], r["tolerance_error_ohm"], r["span_mm"]))
    top = cfg.get("top_n", 12)
    return dict(
        pair=pair,
        layer=a.layer,
        solver=solver,
        target_ohm=target,
        baseline=base,
        start_mm=a.start_mm,
        end_mm=a.end_mm,
        parallel_mm=length,
        adjacent_net=nearest[1] if nearest else None,
        reference_slots=len(ref.slots_mm),
        ignored_overlapping_pour=ref.ignored_overlapping_pour,
        etch_delta_mm=margin,
        candidates=valid[:top],
        rejected=dict(rejected),
        evaluated=len(valid),
        omitted=max(0, len(valid) - top),
        scope_note=(
            ("本板缺少参考铜，预览假设标称参考平面。" if assumed_reference else "")
            + "最长并行段中心截面预览。闭式仅算标称层叠，二维场采用冻结参考铜。"
            + "邻线距离是保守下界，尚未验证完整布线、回流、通道及制造净距。"
        ),
    )
