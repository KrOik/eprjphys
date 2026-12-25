"""EDS QoR TrendChart inline SVG sparkline renderer for Hardware VCS ledger history."""

from __future__ import annotations

import html
import math
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.vcs.metric_catalog import (
    METRIC_ALIASES,
    get_spec,
    quality_direction,
)

_LEDGER_SKIP_KEYS: frozenset[str] = frozenset(
    {
        "exit_code",
        "duration_ms",
        "elapsed_ms",
        "timestamp",
        "timestamp_utc",
        "commit_id",
        "branch",
        "target",
        "status",
        "scope",
        "conditions_hash",
        "source_sha256",
        "tag",
    }
)

_METRIC_PRIORITY: tuple[str, ...] = (
    "worst_ir_drop_mv",
    "worst_max_drop_mv",
    "max_drop_mv",
    "worst_temp_rise_c",
    "peak_temp_rise_c",
    "peak_temp_c",
    "worst_peak_temp_c",
    "return_path_crossings",
    "return_path_delta",
    "impedance_violations",
    "constraint_violations",
    "total_overloaded_vias",
    "critical_ecn",
    "critical_ecns",
    "high_ecn",
    "components",
    "component_count",
    "nets",
    "net_count",
    "copper_layers",
    "total_changes",
    "total_ecn_changes",
)

_GATE_FOR_METRIC: dict[str, str] = {
    "worst_ir_drop_mv": "max_ir_drop_mv",
    "worst_max_drop_mv": "max_ir_drop_mv",
    "max_drop_mv": "max_ir_drop_mv",
    "worst_temp_rise_c": "max_temp_rise_c",
    "peak_temp_rise_c": "max_temp_rise_c",
    "impedance_violations": "max_impedance_violations",
    "critical_ecn": "max_critical_ecn",
    "critical_ecns": "max_critical_ecn",
    "high_ecn": "max_high_ecn",
    "return_path_delta": "max_return_split_increase",
}


def _lookup_gate_threshold(
    key: str,
    gates: Mapping[str, Any] | None,
) -> float | None:
    if not isinstance(gates, Mapping):
        return None
    gate_key = _GATE_FOR_METRIC.get(key)
    if not gate_key:
        canonical = METRIC_ALIASES.get(key)
        gate_key = _GATE_FOR_METRIC.get(canonical or "")
    if not gate_key:
        return None
    val = gates.get(gate_key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _fmt_num(value: float, digits: int = 3) -> str:
    if not math.isfinite(value):
        return "—"
    rounded = round(value, max(0, digits))
    if rounded == 0:
        rounded = 0.0
    if digits <= 0 or float(rounded).is_integer():
        return f"{int(round(rounded))}"
    return f"{rounded:.{digits}f}".rstrip("0").rstrip(".")


def _extract_ledger_series(
    history_ledger: Sequence[Mapping[str, Any]] | None,
    *,
    gates: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract ordered numeric QoR metric time-series with catalog semantics."""
    if not history_ledger:
        return []
    series_map: dict[str, list[dict[str, Any]]] = {}
    for idx, entry in enumerate(history_ledger):
        if not isinstance(entry, Mapping):
            continue
        raw_tag = entry.get("tag")
        raw_commit = entry.get("commit_id") or entry.get("rev") or entry.get("label")
        if isinstance(raw_tag, str) and raw_tag.strip():
            label = raw_tag.strip()[:12]
        elif isinstance(raw_commit, str) and raw_commit.strip():
            label = raw_commit.strip()[:8]
        else:
            label = f"#{idx + 1}"
        cond_hash = entry.get("conditions_hash")
        cond_hash_str = str(cond_hash).strip() if cond_hash else None
        row_scope = str(entry.get("scope") or "board")

        sources: list[Mapping[str, Any]] = []
        nested = entry.get("metrics")
        if isinstance(nested, Mapping):
            sources.append(nested)
        sources.append(entry)
        seen_in_row: set[str] = set()
        for src in sources:
            for key, val in src.items():
                if key in _LEDGER_SKIP_KEYS or key in seen_in_row:
                    continue
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    continue
                fval = float(val)
                if not math.isfinite(fval):
                    continue
                seen_in_row.add(key)
                series_map.setdefault(str(key), []).append(
                    {
                        "rev": label,
                        "value": round(fval, 3),
                        "conditions_hash": cond_hash_str,
                        "scope": row_scope,
                    }
                )

    out: list[dict[str, Any]] = []
    priority_index = {k: i for i, k in enumerate(_METRIC_PRIORITY)}
    ordered_keys = sorted(
        series_map.keys(),
        key=lambda k: (priority_index.get(k, 999), k),
    )
    for key in ordered_keys:
        pts = series_map[key]
        if not pts:
            continue
        spec = get_spec(key)
        title = spec.label_zh if spec is not None else key.replace("_", " ").title()
        unit = spec.unit if spec is not None else ""
        polarity = spec.polarity if spec is not None else "neutral"
        kind = spec.kind if spec is not None else "absolute"
        scope = spec.scope if spec is not None else pts[-1].get("scope", "board")
        digits = spec.digits if spec is not None else 3
        condition_sensitive = spec.condition_sensitive if spec is not None else False

        vals = [float(p["value"]) for p in pts]
        latest = vals[-1]
        prev = vals[-2] if len(vals) >= 2 else latest
        delta = latest - prev
        direction = quality_direction(key, delta)
        threshold = _lookup_gate_threshold(key, gates)

        out.append(
            {
                "key": key,
                "label": title,
                "unit": unit,
                "polarity": polarity,
                "kind": kind,
                "scope": scope,
                "digits": digits,
                "condition_sensitive": condition_sensitive,
                "direction": direction,
                "threshold": threshold,
                "points": pts,
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
                "latest": round(latest, 3),
                "delta": round(delta, 3),
            }
        )
    return out


def _direction_style(direction: str, delta: float, digits: int) -> tuple[str, str, str, str]:
    """Return (stroke_var, dot_var, badge_class, formatted_delta) for a quality direction."""
    if direction == "improved":
        stroke = "var(--quality-improved)"
        dot = "var(--quality-improved)"
        cls = "q-improved"
    elif direction == "degraded":
        stroke = "var(--quality-degraded)"
        dot = "var(--quality-degraded)"
        cls = "q-degraded"
    else:
        stroke = "var(--text-secondary)"
        dot = "var(--quality-neutral)"
        cls = "q-neutral"

    rounded = round(delta, max(0, digits))
    if rounded > 0:
        delta_txt = f"▲ +{_fmt_num(abs(delta), digits)}"
    elif rounded < 0:
        delta_txt = f"▼ -{_fmt_num(abs(delta), digits)}"
    else:
        delta_txt = "— 0"
    return stroke, dot, cls, delta_txt


def _split_condition_segments(
    pts: Sequence[Mapping[str, Any]],
) -> tuple[list[list[int]], list[int]]:
    """Split point indices whenever ``conditions_hash`` changes between consecutive points."""
    if not pts:
        return [], []
    segments: list[list[int]] = [[0]]
    breaks: list[int] = []
    for idx in range(1, len(pts)):
        prev_h = pts[idx - 1].get("conditions_hash")
        curr_h = pts[idx].get("conditions_hash")
        if prev_h != curr_h and (prev_h is not None or curr_h is not None):
            breaks.append(idx)
            segments.append([idx])
        else:
            segments[-1].append(idx)
    return segments, breaks


def render_qor_sparklines_svg(
    history_ledger: Sequence[Mapping[str, Any]] | None,
    *,
    gates: Mapping[str, Any] | None = None,
    series_list: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Render EDS TrendChart inline SVGs with axes, units, thresholds, and polarity colouring."""
    items = (
        list(series_list)
        if series_list is not None
        else _extract_ledger_series(history_ledger, gates=gates)
    )
    if not items:
        return ""

    cards: list[str] = ['<div class="sparkline-grid">']
    width = 360.0
    height = 136.0
    pad_l = 48.0
    pad_r = 18.0
    pad_t = 18.0
    pad_b = 28.0
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    for item in items[:10]:
        pts = item["points"]
        vals = [float(p["value"]) for p in pts]
        digits = int(item["digits"])
        threshold = item.get("threshold")
        unit = str(item["unit"])
        kind = str(item["kind"])
        direction = str(item["direction"])
        delta = float(item["delta"])

        y_samples = list(vals)
        if isinstance(threshold, (int, float)) and math.isfinite(threshold):
            y_samples.append(float(threshold))
        lo = min(y_samples)
        hi = max(y_samples)
        if digits <= 0:
            if abs(hi - lo) <= 1e-9:
                if abs(lo) <= 1e-9:
                    y_min = 0.0
                    y_max = 2.0
                else:
                    step = max(1, int(math.ceil(abs(lo) * 0.2)))
                    y_min = float(
                        max(0, math.floor(lo) - step) if lo >= 0 else math.floor(lo) - step
                    )
                    y_max = float(math.ceil(hi) + step)
            else:
                margin = (hi - lo) * 0.12
                y_min = float(
                    max(0, math.floor(lo - margin)) if lo >= 0 else math.floor(lo - margin)
                )
                y_max = float(math.ceil(hi + margin))
            int_span = int(round(y_max - y_min))
            if int_span < 2:
                y_max = y_min + 2.0
            elif int_span % 2 == 1:
                y_max += 1.0
        elif abs(hi - lo) <= 1e-9:
            pad_span = max(abs(lo) * 0.2, 1.0)
            y_min = max(0.0, lo - pad_span) if lo >= 0 else lo - pad_span
            y_max = hi + pad_span
        else:
            margin = (hi - lo) * 0.12
            y_min = max(0.0, lo - margin) if lo >= 0 else lo - margin
            y_max = hi + margin
        y_span = max(y_max - y_min, 1e-9)

        n = len(vals)
        coords: list[tuple[float, float]] = []
        for idx, val in enumerate(vals):
            x = pad_l + plot_w * (idx / (n - 1)) if n > 1 else pad_l + plot_w * 0.5
            y = pad_t + plot_h * (1.0 - (val - y_min) / y_span)
            coords.append((round(x, 2), round(y, 2)))

        stroke, dot_fill, delta_cls, delta_txt = _direction_style(direction, delta, digits)
        unit_suffix = f" {html.escape(unit)}" if unit else ""

        y_mid = 0.5 * (y_min + y_max)
        if digits <= 0:
            tick_digits = 0
        else:
            tick_digits = max(1, min(digits, 2)) if (y_max - y_min) < 4.0 else min(digits, 2)
        y_ticks = (
            (y_max, pad_t),
            (y_mid, pad_t + plot_h * 0.5),
            (y_min, pad_t + plot_h),
        )
        grid_parts: list[str] = []
        seen_tick_labels: set[str] = set()
        for tick_val, ty in y_ticks:
            ty_r = round(ty, 2)
            tick_lbl = _fmt_num(tick_val, tick_digits)
            label_svg = ""
            if tick_lbl not in seen_tick_labels:
                seen_tick_labels.add(tick_lbl)
                label_svg = (
                    f'<text x="{pad_l - 6:.1f}" y="{ty_r + 4:.1f}" text-anchor="end" '
                    'font-size="11" fill="var(--text-muted)">'
                    f"{html.escape(tick_lbl)}</text>"
                )
            grid_parts.append(
                f'<line x1="{pad_l:.1f}" y1="{ty_r}" x2="{width - pad_r:.1f}" y2="{ty_r}" '
                'stroke="var(--border-subtle)" stroke-width="1" />' + label_svg
            )

        thresh_svg = ""
        if isinstance(threshold, (int, float)) and math.isfinite(threshold):
            ty = round(pad_t + plot_h * (1.0 - (float(threshold) - y_min) / y_span), 2)
            t_lbl = f"阈值 {_fmt_num(float(threshold), min(digits, 2))}"
            if unit:
                t_lbl += f" {unit}"
            t_lbl_y = ty + 13.0 if ty < pad_t + 15.0 else ty - 4.0
            thresh_svg = (
                f'<line x1="{pad_l:.1f}" y1="{ty}" x2="{width - pad_r:.1f}" y2="{ty}" '
                'stroke="var(--verdict-warn)" stroke-width="1.2" stroke-dasharray="5 3" />'
                f'<text x="{width - pad_r:.1f}" y="{t_lbl_y:.1f}" '
                'text-anchor="end" font-size="11" fill="var(--verdict-warn-fg)">'
                f"{html.escape(t_lbl)}</text>"
            )

        condition_sensitive = bool(item.get("condition_sensitive", False))
        if condition_sensitive:
            segments, breaks = _split_condition_segments(pts)
        else:
            segments, breaks = ([list(range(n))] if n > 0 else []), []
        break_svg_parts: list[str] = []
        last_break_label_x: float | None = None
        min_break_label_gap = 52.0
        for b_idx in breaks:
            bx = round(0.5 * (coords[b_idx - 1][0] + coords[b_idx][0]), 2)
            line_svg = (
                f'<line x1="{bx}" y1="{pad_t:.1f}" x2="{bx}" y2="{pad_t + plot_h:.1f}" '
                'stroke="var(--verdict-warn-border)" stroke-width="1.2" stroke-dasharray="3 3" />'
            )
            if last_break_label_x is None or (bx - last_break_label_x) >= min_break_label_gap:
                label_svg = (
                    f'<text x="{bx}" y="{pad_t - 4:.1f}" text-anchor="middle" '
                    'font-size="11" fill="var(--verdict-warn-fg)">工况变更</text>'
                )
                last_break_label_x = bx
            else:
                label_svg = ""
            break_svg_parts.append(line_svg + label_svg)

        poly_parts: list[str] = []
        for seg in segments:
            seg_pts = " ".join(f"{coords[i][0]},{coords[i][1]}" for i in seg)
            poly_parts.append(
                f'<polyline points="{seg_pts}" fill="none" stroke="{stroke}" '
                'stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />'
            )

        dot_parts: list[str] = []
        raw_unit_suffix = f" {unit}" if unit else ""
        for i, (cx, cy) in enumerate(coords):
            is_head = i == n - 1
            tip = f"{pts[i]['rev']}: {_fmt_num(vals[i], digits)}{raw_unit_suffix}"
            if is_head:
                head_y = cy + 16.0 if cy < pad_t + 20.0 else cy - 9.0
                dot_parts.append(
                    f'<circle cx="{cx}" cy="{cy}" r="5.5" fill="var(--bg-recessed)" '
                    'stroke="var(--int-selected)" stroke-width="1.8" />'
                    f'<circle cx="{cx}" cy="{cy}" r="2.8" fill="{dot_fill}">'
                    f"<title>HEAD · {html.escape(tip)}</title></circle>"
                    f'<text x="{cx - 2:.1f}" y="{head_y:.1f}" text-anchor="end" '
                    'font-size="11" fill="var(--accent-fg)">HEAD</text>'
                )
            else:
                dot_parts.append(
                    f'<circle cx="{cx}" cy="{cy}" r="3" fill="{dot_fill}">'
                    f"<title>{html.escape(tip)}</title></circle>"
                )

        x_indices: list[int] = [0]
        if n >= 3:
            x_indices.append(n // 2)
        if n >= 2:
            x_indices.append(n - 1)
        x_label_parts: list[str] = []
        for pos_i, pt_i in enumerate(x_indices):
            lx = coords[pt_i][0]
            anchor = "start" if pos_i == 0 and n > 1 else ("end" if pt_i == n - 1 else "middle")
            x_label_parts.append(
                f'<text x="{lx}" y="{height - 8:.1f}" text-anchor="{anchor}" '
                'font-size="11" fill="var(--text-muted)">'
                f"{html.escape(str(pts[pt_i]['rev']))}</text>"
            )

        latest_num = _fmt_num(float(item["latest"]), digits)
        if kind == "delta" and float(item["latest"]) > 0:
            latest_display = f"+{latest_num}{unit_suffix}"
        else:
            latest_display = f"{latest_num}{unit_suffix}"
        unit_tag = f" ({html.escape(unit)})" if unit else ""
        polarity_note = (
            "中性计数"
            if item["polarity"] == "neutral"
            else ("越低越好" if item["polarity"] == "lower_better" else "越高越好")
        )

        cards.append(
            f'<div class="spark-card" data-metric="{html.escape(item["key"])}" '
            f'data-direction="{html.escape(direction)}">'
            '<div class="spark-head">'
            f'<span class="spark-title">{html.escape(item["label"])}'
            f'<span class="spark-unit">{unit_tag}</span></span>'
            f'<span class="spark-val">{latest_display} '
            f'<span class="quality-delta {delta_cls}">{html.escape(delta_txt)}</span></span>'
            "</div>"
            f'<svg class="qor-sparkline" viewBox="0 0 {int(width)} {int(height)}" '
            'role="img" '
            f'aria-label="{html.escape(item["label"])} 趋势图">'
            + "".join(grid_parts)
            + thresh_svg
            + "".join(break_svg_parts)
            + "".join(poly_parts)
            + "".join(dot_parts)
            + "".join(x_label_parts)
            + "</svg>"
            '<div class="spark-foot">'
            f"<span>范围: {html.escape('全板' if item['scope'] == 'board' else item['scope'])}"
            f" · {polarity_note}</span>"
            f"<span>{len(pts)} 个版本</span>"
            "</div>"
            "</div>"
        )
    cards.append("</div>")
    return "\n".join(cards)


__all__ = [
    "_GATE_FOR_METRIC",
    "_LEDGER_SKIP_KEYS",
    "_METRIC_PRIORITY",
    "_direction_style",
    "_extract_ledger_series",
    "_fmt_num",
    "_lookup_gate_threshold",
    "_split_condition_segments",
    "render_qor_sparklines_svg",
]
