"""100% offline interactive 2D Visual PCB Diff Workbench renderer (EDS v1).

Generates a single-file, zero-external-URL HTML5 + CSS3 + Canvas2D + inline SVG workbench
styled with the unified EprjPhys Design System (EDS) tokens from
``eprjphys.report.design_tokens.EDS_TOKENS_CSS`` and metric semantics from
``eprjphys.vcs.metric_catalog``.

Layout (EDS Design Review):
- Top context bar with neutral A/B revision badges, change summary, theme toggle,
  secondary JSON export, and single PrimaryAction (Export ECN).
- Left panel: JLC layer visibility tree + changed-object tree grouped by kind.
- Centre hero: dark PCB canvas supporting Overlay, Swipe, Blink, and Side-by-Side modes
  with EDS Change-channel encoding (+ green outline, - red dashed, ~ amber outline,
  unchanged dimmed grey; never solid verdict-style fills).
- Right panel: collapsible Inspector for the selected change (before/after A->B values,
  physics attribution rendered as Metric Atoms, technical details in ``data-eds-tech``).
- Bottom collapsible drawer: ECN table, BOM & placement, Netlist, and Physics/QoR
  TrendCharts (axes, unit, gate threshold line, revision labels, HEAD marker, and
  conditions-hash line breaks).

Layering: imports stdlib + ``eprjphys.report.design_tokens`` +
``eprjphys.vcs.{metric_catalog,semantic_diff}``. Never imports ``server``, ``mcp``, or ``cli``.
"""

from __future__ import annotations

import html
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    embed_html_watermark,
)
from eprjphys.report.design_tokens import EDS_TOKENS_CSS
from eprjphys.vcs.metric_catalog import (
    CATALOG,
    METRIC_ALIASES,
    get_spec,
    quality_direction,
)
from eprjphys.vcs.semantic_diff import render_ecn_csv
from eprjphys.version import __version__


def _build_visual_diff_watermark_payload() -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="visual_diff",
        carrier="screen_tile",
        install_fp=install_fp,
        build_stamp=__version__,
    )

__all__ = [
    "render_qor_sparklines_svg",
    "render_visual_diff_html",
]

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

_ATTRIBUTION_KEY_MAP: dict[str, str] = {
    "ir_drop_mv": "max_drop_mv",
    "overloaded_vias": "overloaded_vias_count",
}


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML ``<script>`` element."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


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
) -> str:
    """Render EDS TrendChart inline SVGs with axes, units, thresholds, and polarity colouring."""
    series_list = _extract_ledger_series(history_ledger, gates=gates)
    if not series_list:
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

    for item in series_list[:10]:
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

        # Y-axis gridlines & labels (3 ticks: min, mid, max)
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

        # Threshold line from manifest gates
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

        # Condition-change breaks & polylines (only for condition-sensitive metrics)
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

        # Data points + HEAD marker on last point
        dot_parts: list[str] = []
        for i, (cx, cy) in enumerate(coords):
            is_head = i == n - 1
            tip = f"{pts[i]['rev']}: {_fmt_num(vals[i], digits)}{unit_suffix}"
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

        # X-axis revision labels (first, middle if >=3, last)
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
        polarity_note = "中性计数" if item["polarity"] == "neutral" else (
            "越低越好" if item["polarity"] == "lower_better" else "越高越好"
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


def _strip_external_urls(text: str) -> str:
    """Sanitize display text so no accidental ``http://`` or ``https://`` leaks into HTML."""
    return text.replace("https://", "").replace("http://", "")


def _catalog_payload() -> dict[str, dict[str, Any]]:
    """Compact metric catalog dict embedded in the report for Metric Atom rendering."""
    out: dict[str, dict[str, Any]] = {}
    for key, spec in CATALOG.items():
        out[key] = {
            "label_zh": spec.label_zh,
            "unit": spec.unit,
            "polarity": spec.polarity,
            "kind": spec.kind,
            "scope": spec.scope,
            "digits": spec.digits,
            "condition_sensitive": spec.condition_sensitive,
        }
    for alias, target in _ATTRIBUTION_KEY_MAP.items():
        if target in out and alias not in out:
            out[alias] = dict(out[target])
    return out


def _count_change_kinds(diff_result: Mapping[str, Any]) -> tuple[int, int, int]:
    """Count total added / removed / modified items across BOM, netlist, placement, and layers."""
    added = 0
    removed = 0
    modified = 0
    bd = diff_result.get("bom_diff") or {}
    added += len(bd.get("added") or [])
    removed += len(bd.get("removed") or [])
    modified += len(bd.get("modified") or [])
    modified += len(diff_result.get("placement_diff") or [])
    nd = diff_result.get("netlist_diff") or {}
    added += len(nd.get("added_nets") or [])
    removed += len(nd.get("removed_nets") or [])
    modified += len(nd.get("pin_reassignments") or [])
    for cats in (diff_result.get("layer_diff") or {}).values():
        if not isinstance(cats, Mapping):
            continue
        for kind_obj in cats.values():
            if not isinstance(kind_obj, Mapping):
                continue
            added += len(kind_obj.get("added") or [])
            removed += len(kind_obj.get("removed") or [])
            modified += len(kind_obj.get("modified") or [])
    return added, removed, modified


def _prepare_viewer_data(
    diff_result: Mapping[str, Any],
    *,
    base_label: str,
    head_label: str,
    history_ledger: Sequence[Mapping[str, Any]] | None,
    gates: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    eff_gates = gates if gates is not None else diff_result.get("gates")
    eff_prov = provenance if provenance is not None else diff_result.get("provenance")
    return {
        "schema_version": diff_result.get("schema_version", "eprjphys/vcs-diff/v1"),
        "base_label": base_label,
        "head_label": head_label,
        "summary": diff_result.get("summary") or {},
        "base_meta": diff_result.get("base_meta") or {},
        "head_meta": diff_result.get("head_meta") or {},
        "bom_diff": diff_result.get("bom_diff") or {"added": [], "removed": [], "modified": []},
        "placement_diff": diff_result.get("placement_diff") or [],
        "netlist_diff": diff_result.get("netlist_diff")
        or {"added_nets": [], "removed_nets": [], "pin_reassignments": []},
        "stackup_diff": diff_result.get("stackup_diff") or {},
        "layer_diff": diff_result.get("layer_diff") or {},
        "ecn_items": diff_result.get("ecn_items") or [],
        "physics_attribution": diff_result.get("physics_attribution") or [],
        "physics_verdict": diff_result.get("physics_verdict") or "",
        "base_geometry": diff_result.get("base_geometry") or {},
        "head_geometry": diff_result.get("head_geometry") or {},
        "ecn_csv": render_ecn_csv(diff_result),
        "qor_series": _extract_ledger_series(history_ledger, gates=eff_gates),
        "metric_catalog": _catalog_payload(),
        "provenance": eff_prov if isinstance(eff_prov, Mapping) else {},
    }


def render_visual_diff_html(
    diff_result: Mapping[str, Any],
    *,
    title: str = "EprjPhys 设计审查",
    base_label: str = "Base",
    head_label: str = "Head",
    history_ledger: Sequence[Mapping[str, Any]] | None = None,
    gates: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> str:
    """Render a 100% offline, single-file EDS 2D Visual PCB Diff Workbench HTML."""
    safe_title = html.escape(_strip_external_urls(title))
    safe_base = html.escape(_strip_external_urls(base_label))
    safe_head = html.escape(_strip_external_urls(head_label))

    eff_gates = gates if gates is not None else diff_result.get("gates")
    summary = diff_result.get("summary") or {}
    risks = summary.get("risk_counts") or {}
    c_crit = int(risks.get("critical", 0))
    c_high = int(risks.get("high", 0))
    c_med = int(risks.get("medium", 0))
    c_low = int(risks.get("low", 0))
    c_add, c_rem, c_mod = _count_change_kinds(diff_result)
    ecn_count = len(diff_result.get("ecn_items") or [])

    physics_attr = list(diff_result.get("physics_attribution") or [])
    regressed_cnt = sum(1 for a in physics_attr if a.get("status") == "regressed")
    improved_cnt = sum(1 for a in physics_attr if a.get("status") == "improved")
    if regressed_cnt > 0:
        phys_badge_cls = "q-degraded"
        phys_badge_txt = f"▼ 物理退化 {regressed_cnt}"
    elif improved_cnt > 0:
        phys_badge_cls = "q-improved"
        phys_badge_txt = f"▲ 物理改善 {improved_cnt}"
    elif physics_attr:
        phys_badge_cls = "q-neutral"
        phys_badge_txt = "— 物理稳定"
    else:
        phys_badge_cls = "q-neutral"
        phys_badge_txt = "— 无物理对比"

    base_meta = diff_result.get("base_meta") or {}
    head_meta = diff_result.get("head_meta") or {}
    base_sha = str(base_meta.get("canonical_sha256") or "")[:8]
    head_sha = str(head_meta.get("canonical_sha256") or "")[:8]
    base_rev_txt = f"{safe_base} ({base_sha})" if base_sha else safe_base
    head_rev_txt = f"{safe_head} ({head_sha})" if head_sha else safe_head

    sparklines_html = render_qor_sparklines_svg(history_ledger, gates=eff_gates)
    viewer_data = _prepare_viewer_data(
        diff_result,
        base_label=base_label,
        head_label=head_label,
        history_ledger=history_ledger,
        gates=eff_gates,
        provenance=provenance,
    )
    embedded_json = _safe_json_for_script(viewer_data)

    rendered = _HTML_TEMPLATE.format(
        title=safe_title,
        base_rev=base_rev_txt,
        head_rev=head_rev_txt,
        c_add=c_add,
        c_rem=c_rem,
        c_mod=c_mod,
        c_crit=c_crit,
        c_high=c_high,
        c_med=c_med,
        c_low=c_low,
        ecn_count=ecn_count,
        phys_badge_cls=phys_badge_cls,
        phys_badge_txt=html.escape(phys_badge_txt),
        sparklines_html=sparklines_html,
        embedded_json=embedded_json,
        eds_tokens_css=EDS_TOKENS_CSS,
        css=_WORKBENCH_CSS,
        js=_WORKBENCH_JS,
    )
    return embed_html_watermark(
        rendered,
        _build_visual_diff_watermark_payload(),
        inject_overlay=True,
        inject_copy_guard=True,
        inject_text_zw=True,
    )


_WORKBENCH_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 100%; height: 100%; overflow: hidden;
  background: var(--bg-dialog); color: var(--text-primary);
  font-family: var(--font-ui); font-size: var(--fs-body);
  line-height: var(--lh-body);
  font-variant-numeric: var(--num-variant);
}
button, input, select { font-family: inherit; font-size: var(--fs-body); color: inherit; }
button:focus-visible, input:focus-visible, summary:focus-visible {
  outline: none; box-shadow: var(--int-focus-ring);
}
::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: var(--scroll-track); }
::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: var(--radius); }
::-webkit-scrollbar-thumb:hover { background: var(--scroll-thumb-hover); }

.app-shell {
  display: flex; flex-direction: column; width: 100vw; height: 100vh;
  background: var(--bg-dialog);
}

/* Context Header Bar */
.ctx-bar {
  height: 40px; flex: 0 0 40px;
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3);
  padding: 0 var(--sp-3); background: var(--bg-header);
  border-bottom: 1px solid var(--border-seam);
}
.brand-group { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.brand-icon { width: 22px; height: 22px; flex: 0 0 22px; }
.brand-title {
  font-size: var(--fs-title); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; max-width: 340px;
}
.ctx-sep { color: var(--sep-color); user-select: none; }
.rev-pair {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  font-family: var(--font-mono); font-size: var(--fs-meta); white-space: nowrap;
}
.rev-item {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  padding: 2px var(--sp-2); border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  color: var(--text-primary);
}
.role-badge {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 18px; height: 18px; padding: 0 4px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  line-height: 1;
}
.role-a {
  background: var(--role-a-bg); color: var(--role-a-fg);
  border: 1px solid var(--role-a-border);
}
.role-b {
  background: var(--role-b-bg); color: var(--role-b-fg);
  border: 1px solid var(--role-b-border);
}
.rev-arrow { color: var(--text-muted); font-weight: var(--fw-strong); padding: 0 2px; }

.header-summary { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: nowrap; }
.change-chip {
  display: inline-flex; align-items: center; gap: 3px;
  height: 22px; padding: 0 6px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  background: transparent; line-height: 1; white-space: nowrap;
}
.change-added {
  color: var(--change-added-fg); border: 1px solid var(--change-added);
}
.change-removed {
  color: var(--change-removed-fg); border: 1px dashed var(--change-removed);
}
.change-modified {
  color: var(--change-modified-fg); border: 1px solid var(--change-modified);
}
.change-unchanged {
  color: var(--change-unchanged-fg); border: 1px solid var(--border-control);
}

.phys-summary-btn {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  height: 24px; padding: 0 var(--sp-2); border-radius: var(--radius);
  background: var(--bg-control); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); font-weight: var(--fw-strong); cursor: pointer;
  white-space: nowrap;
}
.phys-summary-btn:hover { background: var(--bg-control-hover); border-color: var(--accent); }
.q-improved { color: var(--quality-improved); }
.q-degraded { color: var(--quality-degraded); }
.q-neutral { color: var(--quality-neutral); }

.header-actions { display: flex; align-items: center; gap: var(--sp-2); flex-shrink: 0; }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: var(--sp-1);
  height: var(--row-h-compact); padding: 0 var(--sp-2); border-radius: var(--radius);
  border: 1px solid var(--border-control); background: var(--bg-control);
  color: var(--text-primary); font-size: var(--fs-body); font-weight: var(--fw-regular);
  cursor: pointer; white-space: nowrap;
  transition: background var(--dur-fast), border-color var(--dur-fast);
}
.btn:hover { background: var(--bg-control-hover); border-color: var(--border-control-hi); }
.btn:active { background: var(--bg-control-active); }
.btn.active {
  background: var(--int-selected-bg); border-color: var(--int-selected);
  color: var(--accent-fg); font-weight: var(--fw-strong);
}
.btn-primary {
  background: var(--accent); border-color: var(--accent);
  color: var(--accent-on); font-weight: var(--fw-strong);
}
.btn-primary:hover { background: var(--accent-hover); border-color: var(--accent-hover); }
.btn-primary:active { background: var(--accent-active); border-color: var(--accent-active); }

/* Main Vertical Split: 3-column Workspace + Bottom Collapsible Drawer */
.main-split {
  flex: 1 1 auto; min-height: 0;
  display: flex; flex-direction: column;
}
.workspace {
  flex: 1 1 auto; min-height: 0;
  display: grid; grid-template-columns: 260px 1fr var(--inspector-w-wide);
}
.workspace.inspector-collapsed {
  grid-template-columns: 260px 1fr 0px;
}
.workspace.inspector-collapsed .inspector-panel {
  display: none;
}

/* Left Panel: Layers + Changed Object Tree */
.left-panel {
  background: var(--bg-dialog); border-right: 1px solid var(--border-seam);
  display: flex; flex-direction: column; min-height: 0; overflow: hidden;
}
.left-block {
  display: flex; flex-direction: column; padding: var(--sp-2);
  border-bottom: 1px solid var(--border-seam); gap: var(--sp-1);
}
.left-block.tree-block {
  flex: 1 1 auto; min-height: 0; border-bottom: none; overflow: hidden;
}
.section-hdr {
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2);
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); line-height: var(--lh-tight);
}
.mini-links { display: flex; gap: var(--sp-2); }
.mini-link {
  background: none; border: none; color: var(--accent-fg);
  font-size: var(--fs-meta); cursor: pointer; padding: 0;
}
.mini-link:hover { text-decoration: underline; }
.layer-list {
  display: flex; flex-direction: column; gap: 2px;
  max-height: 140px; overflow-y: auto;
}
.chk-row {
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-1);
  min-height: var(--row-h-compact); padding: 0 var(--sp-1); border-radius: var(--radius);
  cursor: pointer; border: 1px solid transparent;
}
.chk-row:hover { background: var(--int-hover-bg); }
.chk-left { display: flex; align-items: center; gap: var(--sp-1); min-width: 0; }
.chk-row input { accent-color: var(--accent); cursor: pointer; }
.swatch {
  width: 10px; height: 10px; border-radius: var(--radius); flex: 0 0 10px;
  border: 1px solid var(--border-control);
}
.chk-name {
  font-size: var(--fs-body); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.layer-delta {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
  white-space: nowrap;
}
.kind-grid {
  display: flex; flex-wrap: wrap; gap: var(--sp-1); padding-top: var(--sp-1);
}
.kind-pill {
  display: inline-flex; align-items: center; gap: 4px;
  height: 22px; padding: 0 6px; border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); color: var(--text-secondary); cursor: pointer;
}
.kind-pill input { accent-color: var(--accent); cursor: pointer; }
.legend-strip {
  display: flex; flex-wrap: wrap; gap: var(--sp-2); padding-top: var(--sp-1);
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.legend-item { display: inline-flex; align-items: center; gap: 4px; }
.legend-mark {
  display: inline-flex; align-items: center; justify-content: center;
  width: 16px; height: 14px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  line-height: 1;
}

.search-box {
  width: 100%; height: var(--row-h-compact); padding: 0 var(--sp-2);
  border-radius: var(--radius); border: 1px solid var(--border-control);
  background: var(--bg-recessed); color: var(--text-primary); font-size: var(--fs-body);
}
.search-box:focus { border-color: var(--int-focus); outline: none; }

.object-tree {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  display: flex; flex-direction: column; gap: var(--sp-1);
  padding-right: 2px;
}
.tree-group {
  border: 1px solid var(--border-subtle); border-radius: var(--radius);
  background: var(--bg-recessed);
}
.tree-group summary {
  display: flex; align-items: center; justify-content: space-between;
  min-height: var(--row-h-compact); padding: 0 var(--sp-2); cursor: pointer;
  font-size: var(--fs-body); font-weight: var(--fw-strong);
  background: var(--bg-toolbar); color: var(--text-primary); list-style: none;
}
.tree-group summary::-webkit-details-marker { display: none; }
.tree-group-cnt {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}
.tree-items { display: flex; flex-direction: column; }
.tree-item {
  display: flex; align-items: center; gap: var(--sp-1);
  min-height: var(--row-h-compact); padding: 2px var(--sp-2);
  border: none; border-top: 1px solid var(--border-subtle);
  background: transparent; text-align: left; cursor: pointer; width: 100%;
}
.tree-item:hover { background: var(--int-hover-bg); }
.tree-item.selected {
  background: var(--int-selected-bg);
  box-shadow: inset 2px 0 0 var(--int-selected);
}
.tree-item-lbl {
  flex: 1 1 auto; min-width: 0; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; font-size: var(--fs-body);
  color: var(--text-primary);
}
.tree-item-meta {
  flex: 0 0 auto; font-family: var(--font-mono); font-size: var(--fs-meta);
  color: var(--text-muted); max-width: 72px; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap;
}

/* Centre Hero: PCB Canvas */
.viewport-col {
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--pcb-bg); position: relative;
}
.vp-toolbar {
  height: var(--toolbar-h); flex: 0 0 var(--toolbar-h);
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2);
  padding: 0 var(--sp-2); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
}
.mode-group {
  display: inline-flex; background: var(--bg-recessed);
  border: 1px solid var(--border-control); border-radius: var(--radius);
  padding: 1px; gap: 2px;
}
.mode-btn {
  height: 22px; padding: 0 var(--sp-2); border: none; border-radius: var(--radius);
  background: transparent; color: var(--text-secondary);
  font-size: var(--fs-body); font-weight: var(--fw-regular); cursor: pointer;
}
.mode-btn:hover { background: var(--int-hover-bg); color: var(--text-primary); }
.mode-btn.active {
  background: var(--accent); color: var(--accent-on); font-weight: var(--fw-strong);
}
.vp-controls { display: flex; align-items: center; gap: var(--sp-1); }
.blink-bar {
  display: none; align-items: center; gap: var(--sp-2);
  padding: 0 var(--sp-2); height: 24px; border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.blink-bar.visible { display: inline-flex; }
.blink-bar input[type="range"] { width: 72px; accent-color: var(--accent); }

.canvas-stage {
  flex: 1 1 auto; position: relative; min-height: 0; overflow: hidden;
  background: var(--pcb-bg); cursor: grab; user-select: none;
}
.canvas-stage.dragging { cursor: grabbing; }
.canvas-single, .canvas-dual {
  position: absolute; inset: 0; width: 100%; height: 100%;
}
.canvas-dual {
  display: none; grid-template-columns: 1fr 1fr; gap: 2px;
  background: var(--pcb-frame);
}
.canvas-dual.active { display: grid; }
.dual-pane { position: relative; background: var(--pcb-bg); overflow: hidden; }
.pane-tag {
  position: absolute; top: var(--sp-2); left: var(--sp-2); z-index: 5;
  display: inline-flex; align-items: center; gap: var(--sp-1);
  padding: 2px var(--sp-2); border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  background: var(--bg-header); color: var(--text-primary);
  border: 1px solid var(--border-control); pointer-events: none;
}
canvas { display: block; width: 100%; height: 100%; }
.swipe-handle {
  display: none; position: absolute; top: 0; bottom: 0; width: 2px;
  background: var(--int-selected); z-index: 12; cursor: ew-resize;
}
.swipe-handle.visible { display: block; }
.swipe-knob {
  position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%);
  width: 24px; height: 36px; border-radius: var(--radius);
  background: var(--bg-header); border: 1px solid var(--int-selected);
  display: flex; align-items: center; justify-content: center;
  color: var(--accent-fg); font-weight: var(--fw-strong); font-size: var(--fs-meta);
  box-shadow: var(--shadow-pop);
}
.swipe-tags {
  display: none; position: absolute; top: var(--sp-2); left: var(--sp-2); right: var(--sp-2);
  justify-content: space-between; pointer-events: none; z-index: 6;
}
.swipe-tags.visible { display: flex; }
.swipe-tags .pane-tag { position: static; }

.hover-hud {
  display: none; position: absolute; pointer-events: none; z-index: 20;
  background: var(--bg-header); border: 1px solid var(--int-selected);
  border-radius: var(--radius); padding: var(--sp-1) var(--sp-2);
  font-size: var(--fs-meta); max-width: 280px; color: var(--text-primary);
  box-shadow: var(--shadow-pop);
}
.hover-hud.visible { display: block; }
.hover-hud-sub { color: var(--text-secondary); margin-top: 2px; }

.vp-statusbar {
  height: var(--row-h-compact); flex: 0 0 var(--row-h-compact);
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3);
  padding: 0 var(--sp-2); background: var(--bg-header);
  border-top: 1px solid var(--border-seam);
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-secondary);
}

/* Right Panel: Inspector */
.inspector-panel {
  background: var(--bg-dialog); border-left: 1px solid var(--border-seam);
  display: flex; flex-direction: column; min-height: 0; overflow: hidden;
}
.inspector-hdr {
  height: var(--toolbar-h); flex: 0 0 var(--toolbar-h);
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 var(--sp-3); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
  font-size: var(--fs-section); font-weight: var(--fw-strong);
}
.inspector-body {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  padding: var(--sp-3); display: flex; flex-direction: column; gap: var(--sp-3);
}
.ins-section {
  display: flex; flex-direction: column; gap: var(--sp-2);
  padding-bottom: var(--sp-3); border-bottom: 1px solid var(--border-subtle);
}
.ins-section:last-child { border-bottom: none; padding-bottom: 0; }
.ins-section-title {
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); display: flex; align-items: center; justify-content: space-between;
}
.ins-title-row { display: flex; align-items: flex-start; gap: var(--sp-2); }
.ins-obj-title {
  font-size: var(--fs-title); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); color: var(--text-primary); word-break: break-word;
}
.ins-detail { font-size: var(--fs-body); color: var(--text-secondary); }
.ins-kv-grid {
  display: grid; grid-template-columns: 76px 1fr; gap: var(--sp-1) var(--sp-2);
  font-size: var(--fs-body);
}
.ins-k { color: var(--text-muted); font-size: var(--fs-meta); }
.ins-v { font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-primary); }

.ab-table {
  width: 100%; border-collapse: collapse; font-size: var(--fs-meta);
  background: var(--bg-recessed); border: 1px solid var(--border-subtle);
}
.ab-table th, .ab-table td {
  padding: var(--sp-1) var(--sp-2); border-bottom: 1px solid var(--border-subtle);
  text-align: left; vertical-align: top;
}
.ab-table th { background: var(--bg-toolbar); color: var(--text-secondary); font-weight: 600; }
.ab-table td { font-family: var(--font-mono); word-break: break-word; }

/* Metric Atom */
.metric-atom {
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  border-radius: var(--radius); padding: var(--sp-2);
  display: flex; flex-direction: column; gap: var(--sp-1); cursor: pointer;
}
.metric-atom:hover { border-color: var(--int-selected); background: var(--int-hover-bg); }
.ma-head { display: flex; align-items: baseline; justify-content: space-between; gap: var(--sp-2); }
.ma-label { font-size: var(--fs-body); font-weight: var(--fw-strong); color: var(--text-primary); }
.ma-value-row { display: flex; align-items: baseline; gap: var(--sp-2); flex-wrap: wrap; }
.ma-val {
  font-size: var(--fs-display); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); color: var(--text-primary);
}
.ma-delta {
  font-family: var(--font-mono); font-size: var(--fs-body); font-weight: var(--fw-strong);
}
.ma-ab {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}
.ma-chips { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.prov-chip {
  display: inline-flex; align-items: center; height: 20px; padding: 0 6px;
  border-radius: var(--radius); background: var(--bg-toolbar);
  border: 1px solid var(--border-subtle); font-family: var(--font-mono);
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.cause-list { display: flex; flex-wrap: wrap; gap: var(--sp-1); margin-top: 2px; }
.cause-chip {
  padding: 2px 6px; border-radius: var(--radius); font-size: var(--fs-meta);
  background: var(--bg-control); border: 1px solid var(--border-control);
  color: var(--accent-fg); cursor: pointer;
}
.cause-chip:hover { border-color: var(--accent); background: var(--int-selected-bg); }

.risk-tag {
  display: inline-flex; align-items: center; height: 20px; padding: 0 6px;
  border-radius: var(--radius); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  border: 1px solid var(--border-control);
}
.risk-critical {
  background: var(--verdict-fail-bg); color: var(--verdict-fail-fg);
  border-color: var(--verdict-fail-border);
}
.risk-high {
  background: var(--verdict-warn-bg); color: var(--verdict-warn-fg);
  border-color: var(--verdict-warn-border);
}
.risk-medium {
  background: var(--bg-toolbar); color: var(--change-modified-fg);
  border-color: var(--border-control);
}
.risk-low {
  background: var(--bg-toolbar); color: var(--text-secondary);
  border-color: var(--border-control);
}

.tech-details {
  border: 1px solid var(--border-subtle); border-radius: var(--radius);
  background: var(--bg-recessed); padding: var(--sp-2);
}
.tech-details summary {
  cursor: pointer; font-size: var(--fs-meta); font-weight: var(--fw-strong);
  color: var(--text-secondary);
}
.tech-details-body {
  margin-top: var(--sp-2); display: flex; flex-direction: column; gap: 4px;
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
  word-break: break-all;
}

/* Bottom Collapsible ECN Table Drawer */
.bottom-drawer {
  flex: 0 0 auto; display: flex; flex-direction: column;
  background: var(--bg-dialog); border-top: 1px solid var(--border-seam);
}
.drawer-bar {
  height: var(--toolbar-h); flex: 0 0 var(--toolbar-h);
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2);
  padding: 0 var(--sp-2); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
}
.drawer-tabs { display: inline-flex; align-items: center; gap: var(--sp-1); height: 100%; }
.tab-btn {
  height: 100%; padding: 0 var(--sp-3); border: none;
  border-bottom: 2px solid transparent; background: transparent;
  color: var(--text-secondary); font-size: var(--fs-body); font-weight: var(--fw-regular);
  cursor: pointer; white-space: nowrap;
}
.tab-btn:hover { color: var(--text-primary); }
.tab-btn.active {
  color: var(--accent-fg); border-bottom-color: var(--accent);
  font-weight: var(--fw-strong); background: var(--bg-dialog);
}
.drawer-bar-right { display: flex; align-items: center; gap: var(--sp-2); }
.drawer-body {
  height: 224px; overflow-y: auto; padding: var(--sp-2) var(--sp-3);
  background: var(--bg-dialog);
}
.bottom-drawer.collapsed .drawer-body { display: none; }
.bottom-drawer.collapsed .drawer-bar { border-bottom: none; }
.tab-pane { display: none; flex-direction: column; gap: var(--sp-2); }
.tab-pane.active { display: flex; }

.filter-bar {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--sp-2); flex-wrap: wrap;
}
.filter-bar .search-box { max-width: 280px; }
.chip-row { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.chip {
  height: var(--row-h-compact); padding: 0 var(--sp-2); border-radius: var(--radius);
  border: 1px solid var(--border-control); background: var(--bg-control);
  color: var(--text-secondary); font-size: var(--fs-meta); cursor: pointer;
}
.chip:hover { background: var(--bg-control-hover); color: var(--text-primary); }
.chip.active {
  background: var(--int-selected-bg); border-color: var(--int-selected);
  color: var(--accent-fg); font-weight: var(--fw-strong);
}

.data-table {
  width: 100%; border-collapse: collapse; font-size: var(--fs-body);
  background: var(--bg-recessed); border: 1px solid var(--border-subtle);
}
.data-table th {
  text-align: left; height: var(--row-h-compact); padding: 0 var(--sp-2);
  border-bottom: 1px solid var(--border-seam); color: var(--text-secondary);
  font-size: var(--fs-meta); font-weight: var(--fw-strong);
  position: sticky; top: 0; background: var(--bg-toolbar); z-index: 2;
}
.data-table td {
  height: var(--row-h-compact); padding: 2px var(--sp-2);
  border-bottom: 1px solid var(--border-subtle);
  vertical-align: middle; color: var(--text-primary);
}
.data-table tr.clickable { cursor: pointer; }
.data-table tr.clickable:hover td { background: var(--int-hover-bg); }
.data-table tr.selected td { background: var(--int-selected-bg); }
.mono-cell { font-family: var(--font-mono); font-size: var(--fs-meta); }

/* QoR TrendCharts Grid */
.physics-drawer-layout { display: flex; flex-direction: column; gap: var(--sp-3); }
.physics-atom-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--sp-2);
}
.sparkline-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: var(--sp-2);
}
.spark-card {
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  border-radius: var(--radius); padding: var(--sp-2);
}
.spark-head {
  display: flex; justify-content: space-between; align-items: baseline; gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}
.spark-title {
  font-size: var(--fs-body); font-weight: var(--fw-strong); color: var(--text-primary);
}
.spark-unit { font-weight: var(--fw-regular); color: var(--text-muted); font-size: var(--fs-meta); }
.spark-val {
  font-family: var(--font-mono); font-size: var(--fs-body); font-weight: var(--fw-strong);
  white-space: nowrap;
}
.quality-delta { font-style: normal; font-size: var(--fs-meta); font-weight: var(--fw-strong); }
.qor-sparkline { width: 100%; height: 124px; display: block; }
.spark-foot {
  display: flex; justify-content: space-between; margin-top: var(--sp-1);
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}

.empty-note {
  padding: var(--sp-4) var(--sp-3); text-align: center; color: var(--text-secondary);
  font-size: var(--fs-body); border: 1px dashed var(--border-control);
  border-radius: var(--radius); background: var(--bg-recessed);
}
.net-pill-wrap { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.sub-hdr {
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); margin-top: var(--sp-1);
}

@media (max-width: 1120px) {
  .workspace { grid-template-columns: 224px 1fr var(--inspector-w); }
  .brand-title { max-width: 200px; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
}
"""

_WORKBENCH_JS = r"""
(function() {
  "use strict";
  const rawEl = document.getElementById("eprjphys-diff-data");
  const DATA = JSON.parse(rawEl.textContent || "{}");
  const CATALOG = DATA.metric_catalog || {};

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function readThemeTokens() {
    return {
      pcbBg: cssVar("--pcb-bg"),
      pcbBoard: cssVar("--pcb-board"),
      pcbGrid: cssVar("--pcb-grid"),
      pcbFrame: cssVar("--pcb-frame"),
      pcbText: cssVar("--pcb-text"),
      added: cssVar("--change-added"),
      removed: cssVar("--change-removed"),
      modified: cssVar("--change-modified"),
      unchanged: cssVar("--change-unchanged"),
      unchangedAlpha: parseFloat(cssVar("--change-unchanged-opacity")) || 0.35,
      focus: cssVar("--int-selected"),
      layerTop: cssVar("--pcb-layer-top"),
      layerBottom: cssVar("--pcb-layer-bottom"),
      layerInner: cssVar("--pcb-layer-inner"),
      layerSilkTop: cssVar("--pcb-layer-silk-top"),
      layerSilkBottom: cssVar("--pcb-layer-silk-bottom"),
      layerOutline: cssVar("--pcb-layer-outline"),
      layerMulti: cssVar("--pcb-layer-multi"),
      fontMono: cssVar("--font-mono"),
    };
  }
  let TOK = readThemeTokens();

  function layerColor(name) {
    const low = String(name || "").toLowerCase();
    if (low.includes("top") && low.includes("silk")) return TOK.layerSilkTop;
    if (low.includes("bot") && low.includes("silk")) return TOK.layerSilkBottom;
    if (low.includes("top")) return TOK.layerTop;
    if (low.includes("bot")) return TOK.layerBottom;
    if (low.includes("multi")) return TOK.layerMulti;
    if (low.includes("out")) return TOK.layerOutline;
    return TOK.layerInner;
  }

  const state = {
    mode: "overlay",
    swipeFrac: 0.5,
    blinkHz: 1.5,
    blinkPlaying: true,
    blinkShowHead: true,
    showGrid: true,
    diffOnly: false,
    showLabels: true,
    visibleLayers: new Set(),
    visibleKinds: new Set([
      "traces", "vias", "pads", "pours", "components", "outline", "keepouts"
    ]),
    cam: { scale: 6, ox: 40, oy: 40 },
    targetCam: null,
    focusBox: null,
    selectedEcnId: null,
    cursorWorld: null,
    dragging: false,
    dragMoved: false,
    swipeDragging: false,
    dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
    treeQuery: "",
    ecnSeverity: "all",
    ecnQuery: "",
    bomFilter: "all",
    bomQuery: "",
    drawerCollapsed: false,
    inspectorCollapsed: false,
  };

  const singleCanvas = document.getElementById("cv-main");
  const baseCanvas = document.getElementById("cv-base");
  const headCanvas = document.getElementById("cv-head");
  const stage = document.getElementById("canvas-stage");
  const dualWrap = document.getElementById("canvas-dual");
  const swipeHandle = document.getElementById("swipe-handle");
  const swipeTags = document.getElementById("swipe-tags");
  const blinkBar = document.getElementById("blink-bar");
  const blinkSideEl = document.getElementById("blink-side");
  const hoverHud = document.getElementById("hover-hud");
  const statusCoord = document.getElementById("status-coord");
  const statusZoom = document.getElementById("status-zoom");
  const statusMode = document.getElementById("status-mode");
  const statusSel = document.getElementById("status-sel");
  const workspaceEl = document.getElementById("workspace-grid");
  const bottomDrawer = document.getElementById("bottom-drawer");

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function inferChangeKind(ecn) {
    const t = String((ecn && ecn.title) || "").toLowerCase();
    if (t.includes("added")) return "added";
    if (t.includes("removed")) return "removed";
    return "modified";
  }

  function changeChipHtml(kind, compact) {
    if (kind === "added") {
      return '<span class="change-chip change-added">' + (compact ? "+" : "+ 新增") + "</span>";
    }
    if (kind === "removed") {
      return '<span class="change-chip change-removed">' + (compact ? "−" : "− 删除") + "</span>";
    }
    if (kind === "unchanged") {
      return '<span class="change-chip change-unchanged">' + (compact ? "·" : "未变更") + "</span>";
    }
    return '<span class="change-chip change-modified">' + (compact ? "~" : "~ 修改") + "</span>";
  }

  function riskLabel(sev) {
    if (sev === "critical") return "高风险";
    if (sev === "high") return "高";
    if (sev === "medium") return "中";
    return "低";
  }

  function categoryLabel(cat) {
    const m = {
      bom: "BOM 变更",
      placement: "布局移动",
      netlist: "网表变更",
      routing: "布线",
      via: "过孔",
      pour: "铺铜",
      keepout: "禁布区",
      stackup: "叠层",
      outline: "板框",
    };
    return m[cat] || cat || "其他";
  }

  function collectLayers() {
    const set = new Set(Object.keys(DATA.layer_diff || {}));
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) {
          if (it && it.layer) set.add(it.layer);
        }
      }
    }
    if (set.size === 0) set.add("TopLayer");
    return Array.from(set).sort();
  }

  const ALL_LAYERS = collectLayers();
  ALL_LAYERS.forEach(l => state.visibleLayers.add(l));

  function computeBoardBbox() {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    function acc(b) {
      if (!b || b.length !== 4) return;
      if (b[0] < x0) x0 = b[0];
      if (b[1] < y0) y0 = b[1];
      if (b[2] > x1) x1 = b[2];
      if (b[3] > y1) y1 = b[3];
    }
    acc((DATA.base_meta || {}).bbox_mm);
    acc((DATA.head_meta || {}).bbox_mm);
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const ring of (g.outline || [])) {
        for (const p of ring) acc([p[0], p[1], p[0], p[1]]);
      }
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) acc(it.bbox_mm);
      }
    }
    if (!isFinite(x0) || x1 <= x0 || y1 <= y0) return [0, 0, 50, 50];
    return [x0, y0, x1, y1];
  }
  const BOARD_BBOX = computeBoardBbox();

  function activeCanvasRect() {
    const cv = state.mode === "side-by-side" ? baseCanvas : singleCanvas;
    return cv.getBoundingClientRect();
  }

  function fitBbox(bbox, animate) {
    const rect = activeCanvasRect();
    const w = Math.max(rect.width, 120);
    const h = Math.max(rect.height, 120);
    const bw = Math.max(bbox[2] - bbox[0], 1.5);
    const bh = Math.max(bbox[3] - bbox[1], 1.5);
    const pad = 0.14;
    const scale = Math.min((w * (1 - 2 * pad)) / bw, (h * (1 - 2 * pad)) / bh);
    const cx = 0.5 * (bbox[0] + bbox[2]);
    const cy = 0.5 * (bbox[1] + bbox[3]);
    const next = {
      scale: Math.max(0.5, Math.min(scale, 180)),
      ox: w * 0.5 - cx * scale,
      oy: h * 0.5 - cy * scale,
    };
    if (animate) {
      state.targetCam = next;
    } else {
      state.cam = next;
      state.targetCam = null;
    }
  }

  function focusBbox(bbox) {
    if (!bbox || bbox.length !== 4) {
      state.focusBox = null;
      return;
    }
    const pad = Math.max(2.2, 0.4 * Math.max(bbox[2] - bbox[0], bbox[3] - bbox[1]));
    fitBbox([bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad], true);
    state.focusBox = bbox;
  }

  function worldToScreen(wx, wy, h) {
    return [
      wx * state.cam.scale + state.cam.ox,
      h - (wy * state.cam.scale + state.cam.oy),
    ];
  }

  function screenToWorld(sx, sy, h) {
    return [
      (sx - state.cam.ox) / state.cam.scale,
      ((h - sy) - state.cam.oy) / state.cam.scale,
    ];
  }

  function drawGrid(ctx, w, h) {
    if (!state.showGrid) return;
    let step = 1;
    if (state.cam.scale < 2.5) step = 10;
    else if (state.cam.scale < 7) step = 5;
    else if (state.cam.scale > 28) step = 0.5;
    const [wx0, wy1] = screenToWorld(0, 0, h);
    const [wx1, wy0] = screenToWorld(w, h, h);
    const startX = Math.floor(wx0 / step) * step;
    const startY = Math.floor(wy0 / step) * step;
    ctx.lineWidth = 1;
    for (let x = startX; x <= wx1; x += step) {
      const [sx] = worldToScreen(x, 0, h);
      const major = Math.abs(Math.round(x / (step * 5)) * step * 5 - x) < 1e-4;
      ctx.strokeStyle = major ? TOK.pcbFrame : TOK.pcbGrid;
      ctx.globalAlpha = major ? 0.35 : 0.7;
      ctx.beginPath();
      ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
      ctx.stroke();
    }
    for (let y = startY; y <= wy1; y += step) {
      const [, sy] = worldToScreen(0, y, h);
      const major = Math.abs(Math.round(y / (step * 5)) * step * 5 - y) < 1e-4;
      ctx.strokeStyle = major ? TOK.pcbFrame : TOK.pcbGrid;
      ctx.globalAlpha = major ? 0.35 : 0.7;
      ctx.beginPath();
      ctx.moveTo(0, sy); ctx.lineTo(w, sy);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  function drawPoly(ctx, pts, h, stroke, fillAlpha, lineW, dash) {
    if (!pts || pts.length < 2) return;
    ctx.save();
    if (dash) ctx.setLineDash(dash);
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1], h);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
    if (fillAlpha > 0 && stroke) {
      ctx.save();
      ctx.globalAlpha = fillAlpha;
      ctx.fillStyle = stroke;
      ctx.fill();
      ctx.restore();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lineW || 1.5;
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawTrace(ctx, tr, h, color, alpha, dash, outlineMode) {
    const pts = tr.points || [];
    if (pts.length < 2) return;
    const lw = Math.max(1.6, (tr.width_mm || 0.2) * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineJoin = "round";
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1], h);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    if (outlineMode && lw > 5.0) {
      ctx.lineCap = dash ? "butt" : "round";
      ctx.lineWidth = lw;
      if (dash) {
        const dOn = Math.max(6, Math.round(lw * 0.55));
        const dOff = Math.max(4, Math.round(lw * 0.35));
        ctx.setLineDash([dOn, dOff]);
      }
      ctx.globalAlpha = alpha * (dash ? 0.24 : 0.16);
      ctx.stroke();
      ctx.globalAlpha = alpha;
      ctx.lineWidth = 1.8;
      if (dash) ctx.setLineDash([6, 4]);
      ctx.stroke();
    } else if (dash) {
      ctx.lineCap = "butt";
      const dOn = Math.max(5, Math.round(lw * 0.9));
      const dOff = Math.max(4, Math.round(lw * 0.6));
      ctx.setLineDash([dOn, dOff]);
      ctx.lineWidth = lw;
      ctx.stroke();
    } else {
      ctx.lineCap = "round";
      ctx.lineWidth = lw;
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawVia(ctx, via, h, color, alpha, outlineOnly, dash) {
    const [sx, sy] = worldToScreen(via.x_mm, via.y_mm, h);
    const rOuter = Math.max(3.0, (via.outer_mm || 0.6) * 0.5 * state.cam.scale);
    const rDrill = Math.max(1.2, (via.drill_mm || 0.3) * 0.5 * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    if (outlineOnly) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.arc(sx, sy, rOuter, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.strokeStyle = TOK.pcbText;
      ctx.lineWidth = 1.0;
      ctx.beginPath();
      ctx.arc(sx, sy, rDrill, 0, Math.PI * 2);
      ctx.stroke();
    } else {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(sx, sy, rOuter, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = TOK.pcbBg;
      ctx.beginPath();
      ctx.arc(sx, sy, rDrill, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function drawPad(ctx, pad, h, color, alpha, outlineOnly, dash) {
    const [sx, sy] = worldToScreen(pad.x_mm, pad.y_mm, h);
    const pw = Math.max(3.0, (pad.w_mm || 0.5) * state.cam.scale);
    const ph = Math.max(3.0, (pad.h_mm || 0.5) * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    if (outlineOnly) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.strokeRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
    } else {
      ctx.fillStyle = color;
      ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
    }
    ctx.restore();
  }

  function drawComponent(ctx, comp, h, color, alpha, dash) {
    const bb = comp.bbox_mm;
    if (!bb || bb.length !== 4) return;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x0, y1, Math.max(x1 - x0, 4), Math.max(y0 - y1, 4));
    if (state.showLabels && state.cam.scale >= 3.0 && comp.refdes) {
      ctx.setLineDash([]);
      ctx.fillStyle = color;
      ctx.font = "600 11px " + TOK.fontMono;
      ctx.fillText(comp.refdes, x0 + 2, y1 - 4);
    }
    ctx.restore();
  }

  function renderSnapshotGeom(ctx, geom, w, h, overrideColor, alphaBoost) {
    if (!geom) return;
    if (state.visibleKinds.has("outline")) {
      for (const ring of (geom.outline || [])) {
        drawPoly(ctx, ring, h, overrideColor || TOK.layerOutline, 0.04, 1.5);
      }
    }
    if (state.visibleKinds.has("pours")) {
      for (const pr of (geom.pours || [])) {
        if (!state.visibleLayers.has(pr.layer)) continue;
        const c = overrideColor || layerColor(pr.layer);
        drawPoly(ctx, pr.points, h, c, 0.12 * alphaBoost, 1.1);
      }
    }
    if (state.visibleKinds.has("keepouts")) {
      for (const ko of (geom.keepouts || [])) {
        if (!state.visibleLayers.has(ko.layer)) continue;
        drawPoly(ctx, ko.points, h, overrideColor || TOK.removed, 0.06, 1.2, [4, 3]);
      }
    }
    if (state.visibleKinds.has("traces")) {
      for (const tr of (geom.traces || [])) {
        if (!state.visibleLayers.has(tr.layer)) continue;
        drawTrace(ctx, tr, h, overrideColor || layerColor(tr.layer), alphaBoost, null);
      }
    }
    if (state.visibleKinds.has("pads")) {
      for (const pd of (geom.pads || [])) {
        if (!state.visibleLayers.has(pd.layer)) continue;
        drawPad(ctx, pd, h, overrideColor || layerColor(pd.layer), alphaBoost, false, null);
      }
    }
    if (state.visibleKinds.has("vias")) {
      for (const v of (geom.vias || [])) {
        if (!state.visibleLayers.has(v.layer)) continue;
        drawVia(ctx, v, h, overrideColor || TOK.layerMulti, alphaBoost, false, null);
      }
    }
    if (state.visibleKinds.has("components")) {
      for (const c of (geom.components || [])) {
        if (c.layer && !state.visibleLayers.has(c.layer)) continue;
        drawComponent(ctx, c, h, overrideColor || TOK.layerSilkTop, alphaBoost * 0.85, null);
      }
    }
  }

  function renderDiffOverlay(ctx, w, h) {
    if (!state.diffOnly) {
      renderSnapshotGeom(ctx, DATA.base_geometry, w, h, TOK.unchanged, TOK.unchangedAlpha);
    } else if (state.visibleKinds.has("outline")) {
      for (const ring of ((DATA.head_geometry || {}).outline || [])) {
        drawPoly(ctx, ring, h, TOK.pcbFrame, 0, 1.3);
      }
    }

    const remDash = [5, 3];
    const ldiff = DATA.layer_diff || {};
    for (const [layer, cats] of Object.entries(ldiff)) {
      if (!state.visibleLayers.has(layer)) continue;
      if (state.visibleKinds.has("pours")) {
        for (const p of (cats.pours.removed || [])) {
          drawPoly(ctx, p.points, h, TOK.removed, 0, 1.8, remDash);
        }
        for (const p of (cats.pours.added || [])) {
          drawPoly(ctx, p.points, h, TOK.added, 0.08, 1.8);
        }
        for (const m of (cats.pours.modified || [])) {
          drawPoly(ctx, m.base.points, h, TOK.removed, 0, 1.1, remDash);
          drawPoly(ctx, m.head.points, h, TOK.modified, 0.08, 1.8);
        }
      }
      if (state.visibleKinds.has("keepouts")) {
        for (const k of (cats.keepouts.removed || [])) {
          drawPoly(ctx, k.points, h, TOK.removed, 0, 1.6, remDash);
        }
        for (const k of (cats.keepouts.added || [])) {
          drawPoly(ctx, k.points, h, TOK.added, 0.06, 1.6);
        }
        for (const m of (cats.keepouts.modified || [])) {
          drawPoly(ctx, m.head.points, h, TOK.modified, 0.06, 1.6);
        }
      }
      if (state.visibleKinds.has("traces")) {
        for (const t of (cats.traces.removed || [])) {
          drawTrace(ctx, t, h, TOK.removed, 0.95, remDash, true);
        }
        for (const t of (cats.traces.added || [])) {
          drawTrace(ctx, t, h, TOK.added, 0.95, null, true);
        }
        for (const m of (cats.traces.modified || [])) {
          drawTrace(ctx, m.base, h, TOK.removed, 0.48, remDash, true);
          drawTrace(ctx, m.head, h, TOK.modified, 0.95, null, true);
        }
      }
      if (state.visibleKinds.has("pads")) {
        for (const p of (cats.pads.removed || [])) {
          drawPad(ctx, p, h, TOK.removed, 0.95, true, remDash);
        }
        for (const p of (cats.pads.added || [])) {
          drawPad(ctx, p, h, TOK.added, 0.95, true, null);
        }
        for (const m of (cats.pads.modified || [])) {
          drawPad(ctx, m.head, h, TOK.modified, 0.95, true, null);
        }
      }
      if (state.visibleKinds.has("vias")) {
        for (const v of (cats.vias.removed || [])) {
          drawVia(ctx, v, h, TOK.removed, 0.95, true, remDash);
        }
        for (const v of (cats.vias.added || [])) {
          drawVia(ctx, v, h, TOK.added, 0.95, true, null);
        }
        for (const m of (cats.vias.modified || [])) {
          drawVia(ctx, m.head, h, TOK.modified, 0.95, true, null);
        }
      }
    }

    if (state.visibleKinds.has("components")) {
      const bdiff = DATA.bom_diff || {};
      for (const c of (bdiff.removed || [])) {
        drawComponent(ctx, c, h, TOK.removed, 0.95, remDash);
      }
      for (const c of (bdiff.added || [])) {
        drawComponent(ctx, c, h, TOK.added, 0.95, null);
      }
      for (const m of (bdiff.modified || [])) {
        drawComponent(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, TOK.modified, 0.95, null);
      }
      for (const mv of (DATA.placement_diff || [])) {
        drawComponent(ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, TOK.modified, 0.95, null);
      }
    }
  }

  function drawFocusRing(ctx, h) {
    if (!state.focusBox) return;
    const bb = state.focusBox;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    ctx.save();
    ctx.strokeStyle = TOK.focus;
    ctx.lineWidth = 2.0;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(x0 - 6, y1 - 6, Math.max(x1 - x0, 8) + 12, Math.max(y0 - y1, 8) + 12);
    ctx.restore();
  }

  function drawCrosshair(ctx, w, h) {
    if (!state.cursorWorld) return;
    const [sx, sy] = worldToScreen(state.cursorWorld[0], state.cursorWorld[1], h);
    ctx.save();
    ctx.strokeStyle = TOK.focus;
    ctx.globalAlpha = 0.28;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    ctx.stroke();
    ctx.restore();
  }

  function resizeCanvas(cv) {
    const dpr = window.devicePixelRatio || 1;
    const rect = cv.getBoundingClientRect();
    const tw = Math.max(1, Math.floor(rect.width * dpr));
    const th = Math.max(1, Math.floor(rect.height * dpr));
    if (cv.width !== tw || cv.height !== th) {
      cv.width = tw;
      cv.height = th;
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

  function drawFrame() {
    if (state.targetCam) {
      const k = 0.24;
      state.cam.scale += (state.targetCam.scale - state.cam.scale) * k;
      state.cam.ox += (state.targetCam.ox - state.cam.ox) * k;
      state.cam.oy += (state.targetCam.oy - state.cam.oy) * k;
      if (
        Math.abs(state.cam.scale - state.targetCam.scale) < 0.02 &&
        Math.abs(state.cam.ox - state.targetCam.ox) < 0.5 &&
        Math.abs(state.cam.oy - state.targetCam.oy) < 0.5
      ) {
        state.cam = { ...state.targetCam };
        state.targetCam = null;
      }
    }

    if (state.mode === "side-by-side") {
      const b = resizeCanvas(baseCanvas);
      const hd = resizeCanvas(headCanvas);
      b.ctx.fillStyle = TOK.pcbBg; b.ctx.fillRect(0, 0, b.w, b.h);
      hd.ctx.fillStyle = TOK.pcbBg; hd.ctx.fillRect(0, 0, hd.w, hd.h);
      drawGrid(b.ctx, b.w, b.h);
      drawGrid(hd.ctx, hd.w, hd.h);
      renderSnapshotGeom(b.ctx, DATA.base_geometry, b.w, b.h, null, 0.9);
      renderSnapshotGeom(hd.ctx, DATA.head_geometry, hd.w, hd.h, null, 0.9);
      drawFocusRing(b.ctx, b.h);
      drawFocusRing(hd.ctx, hd.h);
      drawCrosshair(b.ctx, b.w, b.h);
      drawCrosshair(hd.ctx, hd.w, hd.h);
    } else {
      const { ctx, w, h } = resizeCanvas(singleCanvas);
      ctx.fillStyle = TOK.pcbBg;
      ctx.fillRect(0, 0, w, h);
      drawGrid(ctx, w, h);
      if (state.mode === "overlay") {
        renderDiffOverlay(ctx, w, h);
      } else if (state.mode === "swipe") {
        const splitX = Math.round(w * state.swipeFrac);
        swipeHandle.style.left = splitX + "px";
        ctx.save();
        ctx.beginPath(); ctx.rect(0, 0, splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.base_geometry, w, h, null, 0.88);
        ctx.restore();
        ctx.save();
        ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.head_geometry, w, h, null, 0.92);
        ctx.restore();
      } else if (state.mode === "blink") {
        if (state.blinkShowHead) {
          renderSnapshotGeom(ctx, DATA.head_geometry, w, h, null, 0.92);
        } else {
          renderSnapshotGeom(ctx, DATA.base_geometry, w, h, null, 0.88);
        }
      }
      drawFocusRing(ctx, h);
      drawCrosshair(ctx, w, h);
    }

    statusZoom.textContent = "缩放 " + Math.round((state.cam.scale / 6) * 100) + "%";
    requestAnimationFrame(drawFrame);
  }

  let lastBlinkTick = performance.now();
  setInterval(() => {
    if (state.mode !== "blink" || !state.blinkPlaying) return;
    const now = performance.now();
    const intervalMs = 500 / Math.max(0.25, state.blinkHz);
    if (now - lastBlinkTick >= intervalMs) {
      lastBlinkTick = now;
      state.blinkShowHead = !state.blinkShowHead;
      blinkSideEl.textContent = state.blinkShowHead ? "B" : "A";
      blinkSideEl.className = "role-badge " + (state.blinkShowHead ? "role-b" : "role-a");
    }
  }, 50);

  function hitTestEcn(wx, wy) {
    const tol = 8 / Math.max(state.cam.scale, 1);
    for (const ecn of (DATA.ecn_items || [])) {
      const bb = ecn.bbox_mm;
      if (!bb || bb.length !== 4) continue;
      if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
        return { kind: "ecn", item: ecn };
      }
    }
    for (const c of ((DATA.head_geometry || {}).components || [])) {
      const bb = c.bbox_mm;
      if (!bb) continue;
      if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
        return { kind: "comp", item: c };
      }
    }
    return null;
  }

  function bindCanvasEvents(cv) {
    cv.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 && ev.button !== 1) return;
      state.dragging = true;
      state.dragMoved = false;
      state.targetCam = null;
      stage.classList.add("dragging");
      state.dragStart = { x: ev.clientX, y: ev.clientY, ox: state.cam.ox, oy: state.cam.oy };
    });
    cv.addEventListener("mousemove", (ev) => {
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (state.dragging) {
        const dx = ev.clientX - state.dragStart.x;
        const dy = ev.clientY - state.dragStart.y;
        if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.dragMoved = true;
        state.cam.ox = state.dragStart.ox + dx;
        state.cam.oy = state.dragStart.oy - dy;
      }
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      state.cursorWorld = [wx, wy];
      statusCoord.textContent = "X " + wx.toFixed(3) + " mm  Y " + wy.toFixed(3) + " mm";
      const hit = hitTestEcn(wx, wy);
      if (hit && !state.dragging) {
        if (hit.kind === "ecn") {
          hoverHud.innerHTML =
            "<strong>" + esc(hit.item.id + " · " + hit.item.title) + "</strong>" +
            '<div class="hover-hud-sub">' + esc(hit.item.detail) + "</div>";
        } else {
          hoverHud.innerHTML =
            "<strong>" + esc(hit.item.refdes + " (" + (hit.item.value || "—") + ")") +
            '</strong><div class="hover-hud-sub">' +
            esc((hit.item.footprint || "") + " · " + (hit.item.layer || "")) + "</div>";
        }
        hoverHud.style.left = Math.min(rect.width - 280, sx + 14) + "px";
        hoverHud.style.top = Math.max(8, sy - 10) + "px";
        hoverHud.classList.add("visible");
      } else {
        hoverHud.classList.remove("visible");
      }
    });
    cv.addEventListener("click", (ev) => {
      if (state.dragMoved) return;
      const rect = cv.getBoundingClientRect();
      const [wx, wy] = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top, rect.height);
      const hit = hitTestEcn(wx, wy);
      if (hit && hit.kind === "ecn") {
        selectEcn(hit.item.id, false);
      } else if (hit && hit.kind === "comp") {
        const found = (DATA.ecn_items || []).find(e => e.refdes === hit.item.refdes);
        if (found) selectEcn(found.id, false);
      }
    });
    cv.addEventListener("mouseleave", () => { hoverHud.classList.remove("visible"); });
    cv.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      state.targetCam = null;
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
      const nextScale = Math.max(0.4, Math.min(260, state.cam.scale * factor));
      state.cam.scale = nextScale;
      state.cam.ox = sx - wx * nextScale;
      state.cam.oy = (rect.height - sy) - wy * nextScale;
    }, { passive: false });
  }

  [singleCanvas, baseCanvas, headCanvas].forEach(bindCanvasEvents);
  window.addEventListener("mouseup", () => {
    state.dragging = false;
    state.swipeDragging = false;
    stage.classList.remove("dragging");
  });

  swipeHandle.addEventListener("mousedown", (ev) => {
    ev.stopPropagation();
    state.swipeDragging = true;
  });
  window.addEventListener("mousemove", (ev) => {
    if (!state.swipeDragging) return;
    const rect = stage.getBoundingClientRect();
    state.swipeFrac = Math.max(0.03, Math.min(0.97, (ev.clientX - rect.left) / rect.width));
  });

  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".mode-btn").forEach(b => {
      b.classList.toggle("active", b.dataset.mode === mode);
    });
    dualWrap.classList.toggle("active", mode === "side-by-side");
    singleCanvas.style.display = mode === "side-by-side" ? "none" : "block";
    swipeHandle.classList.toggle("visible", mode === "swipe");
    swipeTags.classList.toggle("visible", mode === "swipe");
    blinkBar.classList.toggle("visible", mode === "blink");
    statusMode.textContent = "模式 " + mode.toUpperCase();
    setTimeout(() => fitBbox(BOARD_BBOX, false), 0);
  }

  document.querySelectorAll(".mode-btn").forEach(b => {
    b.addEventListener("click", () => setMode(b.dataset.mode));
  });

  document.getElementById("btn-fit").addEventListener("click", () => fitBbox(BOARD_BBOX, true));
  document.getElementById("btn-grid").addEventListener("click", (ev) => {
    state.showGrid = !state.showGrid;
    ev.currentTarget.classList.toggle("active", state.showGrid);
  });
  document.getElementById("btn-diff-only").addEventListener("click", (ev) => {
    state.diffOnly = !state.diffOnly;
    ev.currentTarget.classList.toggle("active", state.diffOnly);
  });
  document.getElementById("btn-labels").addEventListener("click", (ev) => {
    state.showLabels = !state.showLabels;
    ev.currentTarget.classList.toggle("active", state.showLabels);
  });
  document.getElementById("blink-speed").addEventListener("input", (ev) => {
    state.blinkHz = parseFloat(ev.target.value);
    document.getElementById("blink-hz-val").textContent = state.blinkHz.toFixed(1) + " Hz";
  });
  document.getElementById("blink-toggle").addEventListener("click", (ev) => {
    state.blinkPlaying = !state.blinkPlaying;
    ev.currentTarget.textContent = state.blinkPlaying ? "暂停" : "播放";
  });

  // Theme toggle (light default, toggles light <-> dark)
  const themeBtn = document.getElementById("btn-theme");
  function syncThemeBtn() {
    const isDark = document.documentElement.dataset.theme === "dark";
    themeBtn.textContent = isDark ? "浅色主题" : "深色主题";
  }
  themeBtn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    TOK = readThemeTokens();
    syncThemeBtn();
    buildLayerSidebar();
  });
  syncThemeBtn();

  // Inspector & Drawer collapse toggles
  const btnToggleIns = document.getElementById("btn-toggle-inspector");
  const btnCloseIns = document.getElementById("btn-close-inspector");
  function setInspectorCollapsed(collapsed) {
    state.inspectorCollapsed = collapsed;
    workspaceEl.classList.toggle("inspector-collapsed", collapsed);
    btnToggleIns.classList.toggle("active", !collapsed);
  }
  btnToggleIns.addEventListener("click", () => setInspectorCollapsed(!state.inspectorCollapsed));
  btnCloseIns.addEventListener("click", () => setInspectorCollapsed(true));

  const btnToggleDrawer = document.getElementById("btn-toggle-drawer");
  function setDrawerCollapsed(collapsed) {
    state.drawerCollapsed = collapsed;
    bottomDrawer.classList.toggle("collapsed", collapsed);
    btnToggleDrawer.textContent = collapsed ? "展开抽屉" : "收起抽屉";
    setTimeout(() => fitBbox(BOARD_BBOX, false), 0);
  }
  btnToggleDrawer.addEventListener("click", () => setDrawerCollapsed(!state.drawerCollapsed));

  // Build Layer Tree
  function buildLayerSidebar() {
    const list = document.getElementById("layer-list");
    list.innerHTML = "";
    ALL_LAYERS.forEach((lyr) => {
      const ld = (DATA.layer_diff || {})[lyr] || {};
      let addC = 0, remC = 0, modC = 0;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts"]) {
        if (ld[k]) {
          addC += (ld[k].added || []).length;
          remC += (ld[k].removed || []).length;
          modC += (ld[k].modified || []).length;
        }
      }
      const row = document.createElement("label");
      row.className = "chk-row";
      const checked = state.visibleLayers.has(lyr) ? "checked" : "";
      const swatch = layerColor(lyr);
      const deltaTxt = (addC || remC || modC) ? ("+" + addC + "/-" + remC + "/~" + modC) : "0";
      row.innerHTML =
        '<span class="chk-left">' +
        '<input type="checkbox" ' + checked + ' data-layer="' + esc(lyr) + '">' +
        '<span class="swatch" style="background:' + esc(swatch) + '"></span>' +
        '<span class="chk-name">' + esc(lyr) + "</span>" +
        '</span><span class="layer-delta">' + esc(deltaTxt) + "</span>";
      row.querySelector("input").addEventListener("change", (ev) => {
        if (ev.target.checked) state.visibleLayers.add(lyr);
        else state.visibleLayers.delete(lyr);
      });
      list.appendChild(row);
    });
  }

  document.getElementById("layers-all").addEventListener("click", () => {
    ALL_LAYERS.forEach(l => state.visibleLayers.add(l));
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = true; });
  });
  document.getElementById("layers-none").addEventListener("click", () => {
    state.visibleLayers.clear();
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = false; });
  });
  document.querySelectorAll("#kind-list input").forEach(inp => {
    inp.addEventListener("change", (ev) => {
      const k = ev.target.dataset.kind;
      if (ev.target.checked) state.visibleKinds.add(k);
      else state.visibleKinds.delete(k);
    });
  });

  // Changed-Object Tree grouped by kind
  const GROUP_ORDER = [
    "bom", "placement", "netlist", "routing", "via", "pour", "keepout", "stackup", "outline"
  ];
  function renderObjectTree() {
    const wrap = document.getElementById("object-tree");
    const q = state.treeQuery.trim().toLowerCase();
    const items = (DATA.ecn_items || []).filter(e => {
      if (!q) return true;
      return [e.id, e.title, e.refdes, e.net, e.layer, e.category]
        .join(" ").toLowerCase().includes(q);
    });
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-note">无匹配的变更对象。</div>';
      return;
    }
    const groups = new Map();
    for (const e of items) {
      const g = e.category || "other";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(e);
    }
    const keys = Array.from(groups.keys()).sort((a, b) => {
      const ia = GROUP_ORDER.indexOf(a);
      const ib = GROUP_ORDER.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
    wrap.innerHTML = "";
    keys.forEach((cat, idx) => {
      const list = groups.get(cat);
      const det = document.createElement("details");
      det.className = "tree-group";
      if (idx < 4 || q) det.open = true;
      const sum = document.createElement("summary");
      sum.innerHTML =
        "<span>" + esc(categoryLabel(cat)) + "</span>" +
        '<span class="tree-group-cnt">' + list.length + "</span>";
      det.appendChild(sum);
      const box = document.createElement("div");
      box.className = "tree-items";
      list.forEach(e => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "tree-item" + (state.selectedEcnId === e.id ? " selected" : "");
        btn.dataset.ecnId = e.id;
        const kind = inferChangeKind(e);
        const primary = e.refdes || e.net || e.title;
        const meta = e.layer || e.id;
        btn.innerHTML =
          changeChipHtml(kind, true) +
          '<span class="tree-item-lbl" title="' + esc(e.title) + '">' + esc(primary) + "</span>" +
          '<span class="tree-item-meta">' + esc(meta) + "</span>";
        btn.addEventListener("click", () => selectEcn(e.id, true));
        box.appendChild(btn);
      });
      det.appendChild(box);
      wrap.appendChild(det);
    });
  }

  document.getElementById("tree-search").addEventListener("input", (ev) => {
    state.treeQuery = ev.target.value;
    renderObjectTree();
  });

  // Metric Atom renderer for Physics Attribution
  function qualityDirForAttr(attr) {
    const spec = CATALOG[attr.metric];
    if (spec && spec.polarity === "neutral") return "neutral";
    if (attr.status === "improved") return "improved";
    if (attr.status === "regressed") return "degraded";
    const d = Number(attr.delta);
    if (!spec || !isFinite(d) || d === 0) return "neutral";
    if (spec.polarity === "lower_better") return d < 0 ? "improved" : "degraded";
    return d > 0 ? "improved" : "degraded";
  }

  function formatConditionChip() {
    const cond = (DATA.provenance && DATA.provenance.conditions) || null;
    if (cond && typeof cond === "object") {
      const parts = [];
      if (cond.current_a != null) parts.push(cond.current_a + " A");
      if (cond.voltage_v != null) parts.push(cond.voltage_v + " V");
      if (cond.ambient_c != null) parts.push(cond.ambient_c + " °C");
      if (cond.dx_mm != null) parts.push("网格 " + cond.dx_mm + " mm");
      if (parts.length) return parts.join(" · ");
    }
    return "对比工况";
  }

  function formatSourceChip() {
    const src = DATA.provenance && DATA.provenance.source;
    if (src === "solved") return "实时求解";
    if (src === "cache_memory" || src === "cache_disk") return "缓存结果";
    return "对比归因";
  }

  function buildMetricAtomEl(attr) {
    const spec = CATALOG[attr.metric] || null;
    const label = spec ? spec.label_zh : attr.metric;
    let unit = spec ? spec.unit : (attr.unit && attr.unit !== "count" ? attr.unit : "");
    if (unit === "C") unit = "°C";
    const unitTxt = unit ? (" " + unit) : "";
    const headVal = attr.head_value == null ? "—" : String(attr.head_value);
    const baseVal = attr.base_value == null ? "—" : String(attr.base_value);
    const dNum = Number(attr.delta);
    const dir = qualityDirForAttr(attr);
    const dirCls = dir === "improved"
      ? "q-improved"
      : (dir === "degraded" ? "q-degraded" : "q-neutral");
    let deltaTxt = "— 0";
    if (isFinite(dNum) && dNum !== 0) {
      deltaTxt = (dNum > 0 ? "▲ +" : "▼ ") + dNum + unitTxt;
    }
    const displayVal = (spec && spec.kind === "delta" && Number(attr.head_value) > 0)
      ? ("ΔT +" + headVal + unitTxt)
      : (headVal + unitTxt);
    const scopeTxt = (!attr.target || attr.target === "board") ? "全板" : attr.target;
    const revTxt = "B · " + (DATA.head_label || "Head");

    const card = document.createElement("div");
    card.className = "metric-atom";
    const causesHtml = (attr.suspected_causes || []).slice(0, 6).map(c =>
      '<button type="button" class="cause-chip" data-ecn="' + esc(c.ecn_id) + '">' +
      esc(c.ecn_id) + "</button>"
    ).join("");
    card.innerHTML =
      '<div class="ma-head">' +
      '<span class="ma-label">' + esc(label) + "</span>" +
      '<span class="ma-delta ' + dirCls + '">' + esc(deltaTxt) + "</span>" +
      "</div>" +
      '<div class="ma-value-row">' +
      '<span class="ma-val">' + esc(displayVal) + "</span>" +
      '<span class="ma-ab">A ' + esc(baseVal + unitTxt) + " → B " + esc(headVal + unitTxt) +
      "</span></div>" +
      '<div class="ma-chips">' +
      '<span class="prov-chip" title="范围">' + esc(scopeTxt) + "</span>" +
      '<span class="prov-chip" title="版本">' + esc(revTxt) + "</span>" +
      '<span class="prov-chip" title="工况">' + esc(formatConditionChip()) + "</span>" +
      '<span class="prov-chip" title="来源">' + esc(formatSourceChip()) + "</span>" +
      "</div>" +
      (causesHtml ? '<div class="cause-list">' + causesHtml + "</div>" : "");
    card.addEventListener("click", () => focusBbox(attr.bbox_mm));
    card.querySelectorAll(".cause-chip").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        selectEcn(btn.dataset.ecn, true);
      });
    });
    return card;
  }

  function renderBeforeAfterRows(ecn) {
    const rows = [];
    const bv = ecn.base_value;
    const hv = ecn.head_value;
    if (bv && typeof bv === "object" && hv && typeof hv === "object") {
      const keys = Array.from(new Set([...Object.keys(bv), ...Object.keys(hv)])).sort();
      keys.forEach(k => rows.push([
        k,
        bv[k] == null ? "—" : String(bv[k]),
        hv[k] == null ? "—" : String(hv[k]),
      ]));
    } else if (bv !== null && bv !== undefined || hv !== null && hv !== undefined) {
      const fmtVal = (v) => (
        v == null ? "—" : (typeof v === "object" ? JSON.stringify(v) : String(v))
      );
      rows.push(["值", fmtVal(bv), fmtVal(hv)]);
    }
    if (ecn.refdes) {
      const mv = (DATA.placement_diff || []).find(p => p.refdes === ecn.refdes);
      if (mv) {
        rows.push(["位移", "0", "dX=" + mv.dx_mm + " dY=" + mv.dy_mm + " mm"]);
        if (mv.drot_deg) rows.push(["旋转", "0°", mv.drot_deg + "°"]);
        if (mv.side_flipped) rows.push(["安装面", mv.base_layer, mv.head_layer]);
      }
    }
    if (!rows.length) {
      return '<div class="ins-detail">' + esc(ecn.detail) + "</div>";
    }
    return (
      '<table class="ab-table"><thead><tr><th>属性</th>' +
      '<th><span class="role-badge role-a">A</span> 基线</th>' +
      '<th><span class="role-badge role-b">B</span> 当前</th></tr></thead><tbody>' +
      rows.map(r =>
        "<tr><td>" + esc(r[0]) + "</td><td>" + esc(r[1]) + "</td><td>" + esc(r[2]) + "</td></tr>"
      ).join("") +
      "</tbody></table>"
    );
  }

  function renderInspector() {
    const body = document.getElementById("inspector-body");
    body.innerHTML = "";
    const allAttrs = DATA.physics_attribution || [];
    const ecn = (DATA.ecn_items || []).find(e => e.id === state.selectedEcnId) || null;

    if (!ecn) {
      statusSel.textContent = "未选中对象";
      const empty = document.createElement("div");
      empty.className = "empty-note";
      empty.textContent = "在左侧对象树、画布或下方 ECN 表中选择一个变更对象以查看详情。";
      body.appendChild(empty);
      if (allAttrs.length) {
        const sec = document.createElement("div");
        sec.className = "ins-section";
        sec.innerHTML = '<div class="ins-section-title"><span>物理归因概览</span></div>';
        allAttrs.forEach(a => sec.appendChild(buildMetricAtomEl(a)));
        body.appendChild(sec);
      }
      return;
    }

    statusSel.textContent = "已选 " + ecn.id + (ecn.refdes ? (" · " + ecn.refdes) : "");
    const kind = inferChangeKind(ecn);

    // Section 1: Summary
    const s1 = document.createElement("div");
    s1.className = "ins-section";
    const bbTxt = ecn.bbox_mm
      ? "[" + ecn.bbox_mm.map(v => Number(v).toFixed(2)).join(", ") + "] mm"
      : "—";
    s1.innerHTML =
      '<div class="ins-title-row">' +
      changeChipHtml(kind, false) +
      '<span class="risk-tag risk-' + esc(ecn.severity) + '">风险: ' +
      esc(riskLabel(ecn.severity)) + "</span>" +
      "</div>" +
      '<div class="ins-obj-title">' + esc(ecn.title) + "</div>" +
      '<div class="ins-detail">' + esc(ecn.detail) + "</div>" +
      '<div class="ins-kv-grid">' +
      '<span class="ins-k">编号</span><span class="ins-v">' + esc(ecn.id) + "</span>" +
      '<span class="ins-k">类别</span><span class="ins-v">' +
      esc(categoryLabel(ecn.category)) + "</span>" +
      (ecn.refdes
        ? '<span class="ins-k">位号</span><span class="ins-v">' + esc(ecn.refdes) + "</span>"
        : "") +
      (ecn.net
        ? '<span class="ins-k">网络</span><span class="ins-v">' + esc(ecn.net) + "</span>"
        : "") +
      (ecn.layer
        ? '<span class="ins-k">层</span><span class="ins-v">' + esc(ecn.layer) + "</span>"
        : "") +
      '<span class="ins-k">范围框</span><span class="ins-v">' + esc(bbTxt) + "</span>" +
      "</div>" +
      (ecn.bbox_mm
        ? '<div><button type="button" id="ins-focus-btn" class="btn">定位画布</button></div>'
        : "");
    body.appendChild(s1);
    const focusBtn = s1.querySelector("#ins-focus-btn");
    if (focusBtn) focusBtn.addEventListener("click", () => focusBbox(ecn.bbox_mm));

    // Section 2: Before / After (A -> B)
    const s2 = document.createElement("div");
    s2.className = "ins-section";
    s2.innerHTML =
      '<div class="ins-section-title"><span>变更前后对比</span></div>' +
      renderBeforeAfterRows(ecn);
    body.appendChild(s2);

    // Section 3: Physics Attribution (Metric Atoms)
    const linked = allAttrs.filter(a => {
      if ((a.suspected_causes || []).some(c => c.ecn_id === ecn.id)) return true;
      if (ecn.net && a.target === ecn.net) return true;
      return false;
    });
    const showAttrs = linked.length ? linked : allAttrs.slice(0, 3);
    const s3 = document.createElement("div");
    s3.className = "ins-section";
    s3.innerHTML =
      '<div class="ins-section-title"><span>' +
      (linked.length ? "关联物理归因" : "整板物理影响") +
      "</span></div>";
    if (!showAttrs.length) {
      s3.innerHTML += '<div class="empty-note">本次对比未附带物理求解归因。</div>';
    } else {
      showAttrs.forEach(a => s3.appendChild(buildMetricAtomEl(a)));
    }
    body.appendChild(s3);

    // Section 4: Technical Details (data-eds-tech)
    const bm = DATA.base_meta || {};
    const hm = DATA.head_meta || {};
    const tech = document.createElement("details");
    tech.className = "tech-details";
    tech.setAttribute("data-eds-tech", "");
    tech.innerHTML =
      "<summary>技术详情</summary>" +
      '<div class="tech-details-body" data-eds-tech>' +
      "<div>Schema: " + esc(DATA.schema_version) + "</div>" +
      "<div>Base SHA-256: " + esc(bm.canonical_sha256 || "—") + "</div>" +
      "<div>Head SHA-256: " + esc(hm.canonical_sha256 || "—") + "</div>" +
      "<div>Raw BBox: " + esc(JSON.stringify(ecn.bbox_mm)) + "</div>" +
      "</div>";
    body.appendChild(tech);
  }

  function selectEcn(ecnId, shouldFocus) {
    state.selectedEcnId = ecnId;
    if (state.inspectorCollapsed) setInspectorCollapsed(false);
    const ecn = (DATA.ecn_items || []).find(e => e.id === ecnId);
    if (ecn && shouldFocus) focusBbox(ecn.bbox_mm);
    else if (ecn && ecn.bbox_mm) state.focusBox = ecn.bbox_mm;
    renderObjectTree();
    renderEcnTable();
    renderInspector();
  }

  // Drawer tabs
  function selectTab(tabId) {
    if (state.drawerCollapsed) setDrawerCollapsed(false);
    document.querySelectorAll(".tab-btn").forEach(b => {
      b.classList.toggle("active", b.dataset.tab === tabId);
    });
    document.querySelectorAll(".tab-pane").forEach(p => {
      p.classList.toggle("active", p.id === "tab-" + tabId);
    });
  }
  document.querySelectorAll(".tab-btn").forEach(b => {
    b.addEventListener("click", () => selectTab(b.dataset.tab));
  });
  document.getElementById("hdr-phys-badge").addEventListener("click", () => selectTab("physics"));

  function syncEcnChips() {
    document.querySelectorAll("#ecn-chips .chip").forEach(c => {
      c.classList.toggle("active", c.dataset.sev === state.ecnSeverity);
    });
  }

  function renderEcnTable() {
    const tbody = document.getElementById("ecn-tbody");
    const q = state.ecnQuery.trim().toLowerCase();
    const items = (DATA.ecn_items || []).filter(e => {
      if (state.ecnSeverity !== "all" && e.severity !== state.ecnSeverity) return false;
      if (!q) return true;
      return [e.id, e.title, e.detail, e.refdes, e.net, e.layer, e.category]
        .join(" ").toLowerCase().includes(q);
    });
    if (!items.length) {
      tbody.innerHTML =
        '<tr><td colspan="6" class="empty-note">当前筛选条件下无 ECN 变更记录。</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    items.forEach(item => {
      const tr = document.createElement("tr");
      tr.className = "clickable" + (state.selectedEcnId === item.id ? " selected" : "");
      const kind = inferChangeKind(item);
      const target = [item.refdes, item.net, item.layer].filter(Boolean).join(" · ") || "—";
      tr.innerHTML =
        '<td class="mono-cell">' + esc(item.id) + "</td>" +
        "<td>" + changeChipHtml(kind, false) + "</td>" +
        "<td>" + esc(categoryLabel(item.category)) + "</td>" +
        '<td class="mono-cell">' + esc(target) + "</td>" +
        "<td>" + esc(item.title) + "</td>" +
        '<td><span class="risk-tag risk-' + esc(item.severity) + '">' +
        esc(riskLabel(item.severity)) + "</span></td>";
      tr.addEventListener("click", () => selectEcn(item.id, true));
      tbody.appendChild(tr);
    });
  }

  document.querySelectorAll("#ecn-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.ecnSeverity = c.dataset.sev;
      syncEcnChips();
      renderEcnTable();
    });
  });
  document.getElementById("ecn-search").addEventListener("input", (ev) => {
    state.ecnQuery = ev.target.value;
    renderEcnTable();
  });

  function renderBomTable() {
    const tbody = document.getElementById("bom-tbody");
    const rows = [];
    const bd = DATA.bom_diff || {};
    (bd.added || []).forEach(c => rows.push({
      ref: c.refdes, kind: "added",
      desc: (c.value || "—") + " / " + (c.footprint || "—") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "—", bbox: c.bbox_mm,
    }));
    (bd.removed || []).forEach(c => rows.push({
      ref: c.refdes, kind: "removed",
      desc: (c.value || "—") + " / " + (c.footprint || "—") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "—", bbox: c.bbox_mm,
    }));
    (bd.modified || []).forEach(m => {
      const f = Object.entries(m.fields || {})
        .map(([k, v]) => k + ": " + v.base + " → " + v.head).join("; ");
      rows.push({ ref: m.refdes, kind: "modified", desc: f, move: "—", bbox: m.bbox_mm });
    });
    (DATA.placement_diff || []).forEach(mv => rows.push({
      ref: mv.refdes, kind: "moved",
      desc: mv.side_flipped
        ? ("翻面: " + mv.base_layer + " → " + mv.head_layer)
        : "坐标移动",
      move: "dX=" + mv.dx_mm + " dY=" + mv.dy_mm + " dR=" + mv.drot_deg,
      bbox: mv.bbox_mm,
    }));

    const q = state.bomQuery.trim().toLowerCase();
    const filtered = rows.filter(r => {
      if (state.bomFilter !== "all" && r.kind !== state.bomFilter) return false;
      if (!q) return true;
      return (r.ref + " " + r.desc + " " + r.move).toLowerCase().includes(q);
    });
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-note">无 BOM 或布局变更。</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    filtered.forEach(r => {
      const tr = document.createElement("tr");
      tr.className = "clickable";
      const chipKind = r.kind === "moved" ? "modified" : r.kind;
      tr.innerHTML =
        '<td class="mono-cell"><strong>' + esc(r.ref) + "</strong></td>" +
        "<td>" + changeChipHtml(chipKind, false) + "</td>" +
        "<td>" + esc(r.desc) + "</td>" +
        '<td class="mono-cell">' + esc(r.move) + "</td>";
      tr.addEventListener("click", () => {
        const match = (DATA.ecn_items || []).find(e => e.refdes === r.ref);
        if (match) selectEcn(match.id, true);
        else focusBbox(r.bbox);
      });
      tbody.appendChild(tr);
    });
  }

  document.querySelectorAll("#bom-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.bomFilter = c.dataset.kind;
      document.querySelectorAll("#bom-chips .chip").forEach(x => {
        x.classList.toggle("active", x.dataset.kind === state.bomFilter);
      });
      renderBomTable();
    });
  });
  document.getElementById("bom-search").addEventListener("input", (ev) => {
    state.bomQuery = ev.target.value;
    renderBomTable();
  });

  function renderNetlistTab() {
    const nd = DATA.netlist_diff || {};
    const addBox = document.getElementById("net-added-pills");
    const remBox = document.getElementById("net-removed-pills");
    addBox.innerHTML = (nd.added_nets || []).length
      ? nd.added_nets.map(n =>
          '<span class="change-chip change-added">+ ' + esc(n) + "</span>"
        ).join("")
      : '<span class="ins-k">无</span>';
    remBox.innerHTML = (nd.removed_nets || []).length
      ? nd.removed_nets.map(n =>
          '<span class="change-chip change-removed">− ' + esc(n) + "</span>"
        ).join("")
      : '<span class="ins-k">无</span>';

    const tbody = document.getElementById("net-tbody");
    const pins = nd.pin_reassignments || [];
    if (!pins.length) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty-note">无引脚网络重分配。</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    pins.forEach(p => {
      const tr = document.createElement("tr");
      tr.innerHTML =
        '<td class="mono-cell">' + esc(p.pin_ref) + "</td>" +
        '<td class="mono-cell">' + esc(p.base_net || "NC") + " → " + esc(p.head_net || "NC") +
        '</td><td><span class="risk-tag risk-' + esc(p.risk) + '">' +
        esc(riskLabel(p.risk)) + "</span></td>";
      tbody.appendChild(tr);
    });
  }

  function renderPhysicsTab() {
    const wrap = document.getElementById("physics-cards");
    const items = DATA.physics_attribution || [];
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-note">本次对比未附带物理求解归因。</div>';
      return;
    }
    wrap.innerHTML = "";
    items.forEach(a => wrap.appendChild(buildMetricAtomEl(a)));
  }

  function triggerDownload(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    triggerDownload("eprjphys-ecn-diff.csv", DATA.ecn_csv || "", "text/csv;charset=utf-8");
  });
  document.getElementById("btn-export-json").addEventListener("click", () => {
    const out = (window.__epWatermarkSpec && window.__epWatermarkSpec.seal)
      ? Object.assign({}, DATA, { integrity_seal: window.__epWatermarkSpec.seal })
      : DATA;
    triggerDownload(
      "eprjphys-semantic-diff.json",
      JSON.stringify(out, null, 2),
      "application/json;charset=utf-8"
    );
  });

  buildLayerSidebar();
  renderObjectTree();
  renderEcnTable();
  renderBomTable();
  renderNetlistTab();
  renderPhysicsTab();
  if ((DATA.ecn_items || []).length > 0) {
    selectEcn(DATA.ecn_items[0].id, false);
  } else {
    renderInspector();
  }
  fitBbox(BOARD_BBOX, false);
  requestAnimationFrame(drawFrame);
})();
"""

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
{eds_tokens_css}
{css}
</style>
</head>
<body>
<div class="app-shell">
  <header class="ctx-bar">
    <div class="brand-group">
      <svg class="brand-icon" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="2"
          fill="var(--pcb-bg)" stroke="var(--accent)" stroke-width="1.6"/>
        <path d="M6 16 L10 12 L14 12 L18 8" fill="none"
          stroke="var(--change-added)" stroke-width="1.8" stroke-linecap="round"/>
        <circle cx="6" cy="16" r="2" fill="var(--accent)"/>
        <circle cx="18" cy="8" r="2" fill="var(--change-added)"/>
        <circle cx="17" cy="16" r="1.8" fill="var(--change-modified)"/>
      </svg>
      <span class="brand-title">{title}</span>
      <span class="ctx-sep">›</span>
      <div class="rev-pair">
        <span class="rev-item"><span class="role-badge role-a">A</span>{base_rev}</span>
        <span class="rev-arrow">→</span>
        <span class="rev-item"><span class="role-badge role-b">B</span>{head_rev}</span>
      </div>
    </div>

    <div class="header-summary">
      <span class="change-chip change-added" title="新增对象">+{c_add}</span>
      <span class="change-chip change-removed" title="删除对象">−{c_rem}</span>
      <span class="change-chip change-modified" title="修改对象">~{c_mod}</span>
      <button type="button" id="hdr-phys-badge"
        class="phys-summary-btn {phys_badge_cls}">{phys_badge_txt}</button>
    </div>

    <div class="header-actions">
      <button type="button" id="btn-theme" class="btn">深色主题</button>
      <button type="button" id="btn-export-json" class="btn">导出 JSON</button>
      <button type="button" id="btn-export-csv" class="btn btn-primary">导出 ECN</button>
    </div>
  </header>

  <div class="main-split">
    <main id="workspace-grid" class="workspace">
      <aside class="left-panel">
        <div class="left-block">
          <div class="section-hdr">
            <span>图层与显示</span>
            <span class="mini-links">
              <button type="button" id="layers-all" class="mini-link">全选</button>
              <button type="button" id="layers-none" class="mini-link">清空</button>
            </span>
          </div>
          <div id="layer-list" class="layer-list"></div>
          <div id="kind-list" class="kind-grid">
            <label class="kind-pill"><input type="checkbox" checked data-kind="traces">走线</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="vias">过孔</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="pads">焊盘</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="pours">铺铜</label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="components">元件
            </label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="outline">板框
            </label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="keepouts">禁布
            </label>
          </div>
          <div class="legend-strip" aria-label="变更编码图例">
            <span class="legend-item">
              <span class="legend-mark change-added">+</span>新增
            </span>
            <span class="legend-item">
              <span class="legend-mark change-removed">−</span>删除
            </span>
            <span class="legend-item">
              <span class="legend-mark change-modified">~</span>修改
            </span>
            <span class="legend-item">
              <span class="legend-mark change-unchanged">·</span>未变
            </span>
          </div>
        </div>

        <div class="left-block tree-block">
          <div class="section-hdr">
            <span>变更对象树</span>
            <span class="tree-group-cnt">{ecn_count} 项</span>
          </div>
          <input id="tree-search" class="search-box" type="search"
            placeholder="筛选位号、网络、层…">
          <div id="object-tree" class="object-tree"></div>
        </div>
      </aside>

      <section class="viewport-col">
        <div class="vp-toolbar">
          <div class="mode-group" role="tablist" aria-label="对比模式">
            <button type="button" class="mode-btn active" data-mode="overlay">Overlay</button>
            <button type="button" class="mode-btn" data-mode="swipe">Swipe</button>
            <button type="button" class="mode-btn" data-mode="blink">Blink</button>
            <button type="button" class="mode-btn" data-mode="side-by-side">并排</button>
          </div>
          <div id="blink-bar" class="blink-bar">
            <button type="button" id="blink-toggle" class="btn">暂停</button>
            <input id="blink-speed" type="range" min="0.5" max="4.0" step="0.5" value="1.5">
            <span id="blink-hz-val">1.5 Hz</span>
            <span id="blink-side" class="role-badge role-b">B</span>
          </div>
          <div class="vp-controls">
            <button type="button" id="btn-fit" class="btn">适配</button>
            <button type="button" id="btn-grid" class="btn active">网格</button>
            <button type="button" id="btn-diff-only" class="btn">仅变更</button>
            <button type="button" id="btn-labels" class="btn active">位号</button>
            <button type="button" id="btn-toggle-inspector" class="btn active">检查器</button>
          </div>
        </div>

        <div id="canvas-stage" class="canvas-stage">
          <canvas id="cv-main" class="canvas-single"></canvas>
          <div id="canvas-dual" class="canvas-dual">
            <div class="dual-pane">
              <span class="pane-tag"><span class="role-badge role-a">A</span>{base_rev}</span>
              <canvas id="cv-base"></canvas>
            </div>
            <div class="dual-pane">
              <span class="pane-tag"><span class="role-badge role-b">B</span>{head_rev}</span>
              <canvas id="cv-head"></canvas>
            </div>
          </div>
          <div id="swipe-tags" class="swipe-tags">
            <span class="pane-tag"><span class="role-badge role-a">A</span>基线（左）</span>
            <span class="pane-tag"><span class="role-badge role-b">B</span>当前（右）</span>
          </div>
          <div id="swipe-handle" class="swipe-handle" title="拖动卷帘对比 A 与 B">
            <div class="swipe-knob">⇄</div>
          </div>
          <div id="hover-hud" class="hover-hud"></div>
        </div>

        <div class="vp-statusbar">
          <span id="status-coord">X 0.000 mm  Y 0.000 mm</span>
          <span id="status-sel">未选中对象</span>
          <span id="status-mode">模式 OVERLAY</span>
          <span id="status-zoom">缩放 100%</span>
        </div>
      </section>

      <aside id="inspector-panel" class="inspector-panel">
        <div class="inspector-hdr">
          <span>检查器</span>
          <button type="button" id="btn-close-inspector" class="btn"
            aria-label="收起检查器">收起</button>
        </div>
        <div id="inspector-body" class="inspector-body"></div>
      </aside>
    </main>

    <section id="bottom-drawer" class="bottom-drawer">
      <div class="drawer-bar">
        <div class="drawer-tabs" role="tablist" aria-label="审查明细抽屉">
          <button type="button" class="tab-btn active"
            data-tab="ecn">ECN 变更表 ({ecn_count})</button>
          <button type="button" class="tab-btn" data-tab="bom">BOM 与布局</button>
          <button type="button" class="tab-btn" data-tab="netlist">网表变更</button>
          <button type="button" class="tab-btn" data-tab="physics">物理归因与 QoR 趋势</button>
        </div>
        <div class="drawer-bar-right">
          <span class="risk-tag risk-critical">高风险 {c_crit}</span>
          <span class="risk-tag risk-high">高 {c_high}</span>
          <span class="risk-tag risk-medium">中 {c_med}</span>
          <span class="risk-tag risk-low">低 {c_low}</span>
          <button type="button" id="btn-toggle-drawer" class="btn">收起抽屉</button>
        </div>
      </div>

      <div class="drawer-body">
        <div id="tab-ecn" class="tab-pane active">
          <div class="filter-bar">
            <input id="ecn-search" class="search-box" type="search"
              placeholder="搜索 ECN 编号、位号、网络、描述…">
            <div id="ecn-chips" class="chip-row">
              <button type="button" class="chip active" data-sev="all">全部</button>
              <button type="button" class="chip" data-sev="critical">高风险</button>
              <button type="button" class="chip" data-sev="high">高</button>
              <button type="button" class="chip" data-sev="medium">中</button>
              <button type="button" class="chip" data-sev="low">低</button>
            </div>
          </div>
          <table class="data-table">
            <thead>
              <tr>
                <th>编号</th>
                <th>变更</th>
                <th>类别</th>
                <th>对象</th>
                <th>说明</th>
                <th>风险</th>
              </tr>
            </thead>
            <tbody id="ecn-tbody"></tbody>
          </table>
        </div>

        <div id="tab-bom" class="tab-pane">
          <div class="filter-bar">
            <input id="bom-search" class="search-box" type="search"
              placeholder="搜索位号、参数、封装…">
            <div id="bom-chips" class="chip-row">
              <button type="button" class="chip active" data-kind="all">全部</button>
              <button type="button" class="chip" data-kind="added">新增</button>
              <button type="button" class="chip" data-kind="removed">删除</button>
              <button type="button" class="chip" data-kind="modified">参数修改</button>
              <button type="button" class="chip" data-kind="moved">布局移动</button>
            </div>
          </div>
          <table class="data-table">
            <thead><tr><th>位号</th><th>变更</th><th>说明</th><th>偏移/层</th></tr></thead>
            <tbody id="bom-tbody"></tbody>
          </table>
        </div>

        <div id="tab-netlist" class="tab-pane">
          <div class="sub-hdr">新增网络</div>
          <div id="net-added-pills" class="net-pill-wrap"></div>
          <div class="sub-hdr">删除网络</div>
          <div id="net-removed-pills" class="net-pill-wrap"></div>
          <div class="sub-hdr">引脚网络重分配</div>
          <table class="data-table">
            <thead><tr><th>引脚</th><th>A → B</th><th>风险</th></tr></thead>
            <tbody id="net-tbody"></tbody>
          </table>
        </div>

        <div id="tab-physics" class="tab-pane">
          <div class="physics-drawer-layout">
            <div class="sub-hdr">物理归因（Metric Atoms）</div>
            <div id="physics-cards" class="physics-atom-grid"></div>
            <div class="sub-hdr">历史 QoR 趋势</div>
            <div id="qor-sparklines">{sparklines_html}</div>
          </div>
        </div>
      </div>
    </section>
  </div>
</div>

<script id="eprjphys-diff-data" type="application/json">{embedded_json}</script>
<script>{js}</script>
</body>
</html>
"""
