"""Zero-Pillow non-occluding SVG callout annotator for tutorial screenshots."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import html
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .doctor import _find_chrome_executable
from .privacy import parse_png_info
from .schema import AnnotationSpec

OVERLAY_ELEMENT_ID = "__docs_pipeline_annotator__"

DEFAULT_PROTECTED_SELECTORS: tuple[str, ...] = (
    ".kpi-card",
    ".eds-metric-atom",
    ".eds-kpi",
    ".flt-kpi",
    "table",
    "#edsContextBar",
    ".banner",
    ".pw-bar",
    ".dirty-tag",
    ".risk-badge",
    ".risk-pill",
    ".eds-status-pill",
    ".eds-badge",
    ".eds-chip",
    ".gnd-cursor-chip",
    ".eds-tabs",
    ".gnd-view-tabs",
    ".gnd-subtabs",
    ".tabs",
    ".flt-chart-card",
    ".flt-chart-sub",
    ".flt-svg-host",
    ".flt-bom-card",
    ".flt-sch-card",
    ".flt-port-pill",
    ".flt-detected-list",
    ".flt-detected-head",
    ".flt-context-title",
    ".flt-card-head h3",
    ".flt-chart-legend",
    ".flt-form",
    ".gnd-curve-card",
    ".gnd-curve-head",
    ".gnd-plot-window",
    ".btn",
    "#edsInspectorBody",
)

_DEFAULT_PALETTE: tuple[str, ...] = (
    "#FF9F1C",  # Amber
    "#38BDF8",  # Sky
    "#34D399",  # Emerald
    "#F472B6",  # Pink
    "#A78BFA",  # Violet
    "#FB7185",  # Rose
)

_RECT_HINT_RE = re.compile(
    r"^rect\s*:\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _Rect:
    x: float
    y: float
    width: float
    height: float

    @property
    def x2(self) -> float:
        return self.x + self.width

    @property
    def y2(self) -> float:
        return self.y + self.height

    @property
    def cx(self) -> float:
        return self.x + self.width * 0.5

    @property
    def cy(self) -> float:
        return self.y + self.height * 0.5

    def intersection_area(self, other: _Rect) -> float:
        ix1 = max(self.x, other.x)
        iy1 = max(self.y, other.y)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        return (ix2 - ix1) * (iy2 - iy1)

    def to_dict(self) -> dict[str, float]:
        return {
            "x": round(self.x, 2),
            "y": round(self.y, 2),
            "width": round(self.width, 2),
            "height": round(self.height, 2),
        }


def _estimate_callout_size(label: str) -> tuple[float, float]:
    """Estimate callout pill (width, height) accounting for CJK and ASCII glyph widths."""
    text_px = 0.0
    for ch in label:
        text_px += 13.5 if ord(ch) > 127 else 8.0
    width = max(56.0, min(420.0, text_px + 26.0))
    height = 28.0
    return width, height


_VIEWPORT_MARGIN = 4.0
_PRIMARY_GAP = 10.0
_GAP_OFFSETS: tuple[float, ...] = (0.0, 14.0, 32.0, 56.0, 86.0)
_COLLISION_SCORE_THRESHOLD = 50_000.0


def _clamp_x_to_viewport(x: float, cw: float, viewport_w: float, margin: float) -> float:
    max_x = max(margin, viewport_w - cw - margin)
    return min(max(margin, x), max_x)


def _clamp_y_to_viewport(y: float, ch: float, viewport_h: float, margin: float) -> float:
    max_y = max(margin, viewport_h - ch - margin)
    return min(max(margin, y), max_y)


def _rect_distance_to_target(cand: _Rect, target: _Rect) -> float:
    """Shortest edge-to-edge Euclidean distance between *cand* and *target*."""
    dx = max(0.0, target.x - cand.x2, cand.x - target.x2)
    dy = max(0.0, target.y - cand.y2, cand.y - target.y2)
    return (dx * dx + dy * dy) ** 0.5


def _candidate_callout_rects(
    target: _Rect,
    cw: float,
    ch: float,
    viewport_w: float,
    viewport_h: float,
    preferred: str,
) -> list[tuple[str, _Rect]]:
    default_order = ["top-outside", "bottom-outside", "right-outside", "left-outside"]
    if preferred in default_order:
        order = [preferred] + [s for s in default_order if s != preferred]
    else:
        order = default_order

    margin = _VIEWPORT_MARGIN
    candidates: list[tuple[str, _Rect]] = []
    seen_rects: set[tuple[float, float]] = set()

    def _add(side_label: str, x: float, y: float) -> None:
        key = (round(x, 1), round(y, 1))
        if key in seen_rects:
            return
        seen_rects.add(key)
        candidates.append((side_label, _Rect(x=x, y=y, width=cw, height=ch)))

    for offset in _GAP_OFFSETS:
        gap = _PRIMARY_GAP + offset
        for side in order:
            if side in ("top-outside", "bottom-outside"):
                y = (target.y - ch - gap) if side == "top-outside" else (target.y2 + gap)
                x_positions: list[float] = [
                    target.cx - cw * 0.5,
                    target.x,
                    target.x2 - cw,
                ]
                if target.width > cw * 1.25:
                    span = target.width - cw
                    for frac in (0.2, 0.35, 0.65, 0.8):
                        x_positions.append(target.x + span * frac)
                x_positions.extend(
                    [
                        target.x - cw * 0.5,
                        target.x2 - cw * 0.5,
                        target.x - cw - _PRIMARY_GAP,
                        target.x2 + _PRIMARY_GAP,
                    ]
                )
                for x_raw in x_positions:
                    _add(side, x_raw, y)
                    x_clamped = _clamp_x_to_viewport(x_raw, cw, viewport_w, margin)
                    if abs(x_clamped - x_raw) > 0.5:
                        _add(side, x_clamped, y)
            else:
                x = (target.x - cw - gap) if side == "left-outside" else (target.x2 + gap)
                y_positions: list[float] = [
                    target.cy - ch * 0.5,
                    target.y,
                    target.y2 - ch,
                ]
                if target.height > ch * 1.8:
                    span = target.height - ch
                    for frac in (0.2, 0.35, 0.65, 0.8):
                        y_positions.append(target.y + span * frac)
                y_positions.extend(
                    [
                        target.y - ch * 0.5,
                        target.y2 - ch * 0.5,
                        target.y - ch - _PRIMARY_GAP,
                        target.y2 + _PRIMARY_GAP,
                    ]
                )
                for y_raw in y_positions:
                    _add(side, x, y_raw)
                    y_clamped = _clamp_y_to_viewport(y_raw, ch, viewport_h, margin)
                    if abs(y_clamped - y_raw) > 0.5:
                        _add(side, x, y_clamped)

    # Radial/corner offsets around the four corners of the target
    for offset in _GAP_OFFSETS[:3]:
        g = _PRIMARY_GAP + offset
        corner_specs = [
            ("top-outside", target.x - cw - g, target.y - ch - g),
            ("top-outside", target.x2 + g, target.y - ch - g),
            ("bottom-outside", target.x - cw - g, target.y2 + g),
            ("bottom-outside", target.x2 + g, target.y2 + g),
        ]
        for side_label, cx_raw, cy_raw in corner_specs:
            _add(side_label, cx_raw, cy_raw)

    return candidates


def _score_candidate(
    cand: _Rect,
    side: str,
    preferred: str,
    viewport_w: float,
    viewport_h: float,
    protected_rects: list[_Rect],
    target_rects: list[_Rect],
    placed_rects: list[_Rect],
    *,
    anchor_target: _Rect | None = None,
) -> float:
    penalty = 0.0

    # Heavy penalty for extending outside the viewport
    margin = _VIEWPORT_MARGIN
    overflow_x = max(0.0, margin - cand.x) + max(0.0, cand.x2 - (viewport_w - margin))
    overflow_y = max(0.0, margin - cand.y) + max(0.0, cand.y2 - (viewport_h - margin))
    if overflow_x > 0 or overflow_y > 0:
        penalty += 1_000_000.0 + (overflow_x + overflow_y) * 1000.0

    # Never cover protected data widgets, target elements, or existing callouts
    for rect in protected_rects:
        area = cand.intersection_area(rect)
        if area > 0:
            penalty += 100_000.0 + area * 10.0

    for rect in target_rects:
        area = cand.intersection_area(rect)
        if area > 0:
            penalty += 80_000.0 + area * 10.0

    for rect in placed_rects:
        area = cand.intersection_area(rect)
        if area > 0:
            penalty += 60_000.0 + area * 10.0

    # Small preference tie-breaker if an explicit side was requested
    if preferred != "auto" and side != preferred:
        penalty += 50.0

    if anchor_target is not None:
        dist = _rect_distance_to_target(cand, anchor_target)
        penalty += dist * 2.0
        penalty += 0.05 * (abs(cand.cx - anchor_target.cx) + abs(cand.cy - anchor_target.cy))

    return penalty


def _find_safe_viewport_candidate(
    anchor_target: _Rect | None,
    cw: float,
    ch: float,
    viewport_w: float,
    viewport_h: float,
    protected_rects: list[_Rect],
    target_rects: list[_Rect],
    placed_rects: list[_Rect],
    preferred: str,
) -> tuple[str, _Rect] | None:
    """Search the viewport (grid + obstacle-edge strips) for a zero-occlusion placement."""
    margin = _VIEWPORT_MARGIN
    max_x = viewport_w - cw - margin
    max_y = viewport_h - ch - margin
    if max_x < margin or max_y < margin:
        return None

    obstacles = [*protected_rects, *target_rects, *placed_rects]
    step_x = max(18.0, min(48.0, cw * 0.25))
    step_y = max(12.0, min(28.0, ch * 0.5))

    xs_set: set[float] = {margin, max_x}
    ys_set: set[float] = {margin, max_y}

    x_cur = margin
    while x_cur <= max_x:
        xs_set.add(round(x_cur, 1))
        x_cur += step_x

    y_cur = margin
    while y_cur <= max_y:
        ys_set.add(round(y_cur, 1))
        y_cur += step_y

    if anchor_target is not None:
        for x_val in (anchor_target.cx - cw * 0.5, anchor_target.x, anchor_target.x2 - cw):
            if margin <= x_val <= max_x:
                xs_set.add(round(x_val, 1))
        for y_val in (anchor_target.cy - ch * 0.5, anchor_target.y, anchor_target.y2 - ch):
            if margin <= y_val <= max_y:
                ys_set.add(round(y_val, 1))

    for obs in obstacles:
        for x_val in (obs.x - cw - 2.0, obs.x2 + 2.0):
            if margin <= x_val <= max_x:
                xs_set.add(round(x_val, 1))
        for y_val in (obs.y - ch - 2.0, obs.y2 + 2.0):
            if margin <= y_val <= max_y:
                ys_set.add(round(y_val, 1))

    xs = sorted(xs_set)
    ys = sorted(ys_set)

    # Sort (x, y) pairs by preference / proximity to anchor_target so first zero-overlap wins
    scored_coords: list[tuple[float, float, float]] = []
    for y in ys:
        cy = y + ch * 0.5
        for x in xs:
            cx = x + cw * 0.5
            if anchor_target is not None:
                dx = max(0.0, anchor_target.x - (x + cw), x - anchor_target.x2)
                dy = max(0.0, anchor_target.y - (y + ch), y - anchor_target.y2)
                dist = (dx * dx + dy * dy) ** 0.5
                align = 0.02 * (abs(cx - anchor_target.cx) + abs(cy - anchor_target.cy))
                side_pen = 0.0
                if (
                    (preferred == "top-outside" and y + ch > anchor_target.y)
                    or (preferred == "bottom-outside" and y < anchor_target.y2)
                    or (preferred == "left-outside" and x + cw > anchor_target.x)
                    or (preferred == "right-outside" and x < anchor_target.x2)
                ):
                    side_pen = 20.0
                rank = dist + align + side_pen
            else:
                # Prefer top-right then bottom-right open margin when target is absent
                rank = (max_x - x) * 0.5 + y
            scored_coords.append((rank, x, y))

    scored_coords.sort(key=lambda item: item[0])

    for _rank, x, y in scored_coords:
        cand = _Rect(x=x, y=y, width=cw, height=ch)
        if any(cand.intersection_area(obs) > 0 for obs in obstacles):
            continue
        if anchor_target is None:
            return ("safe-margin-fallback", cand)
        if cand.y2 <= anchor_target.y:
            side = "top-outside"
        elif cand.y >= anchor_target.y2:
            side = "bottom-outside"
        elif cand.x2 <= anchor_target.x:
            side = "left-outside"
        elif cand.x >= anchor_target.x2:
            side = "right-outside"
        else:
            side = "safe-margin-fallback"
        return (side, cand)

    return None


def _compute_non_occluding_placements(
    annotations: list[AnnotationSpec],
    target_rects: list[_Rect | None],
    protected_rects: list[_Rect],
    viewport_w: float,
    viewport_h: float,
) -> list[dict[str, Any]]:
    """Compute non-overlapping callout coordinates in safe outside zones."""
    active_targets = [r for r in target_rects if r is not None]
    placed_callouts: list[_Rect] = []
    placements: list[dict[str, Any]] = []

    for idx, ann in enumerate(annotations):
        color = ann.color or _DEFAULT_PALETTE[idx % len(_DEFAULT_PALETTE)]
        cw, ch = _estimate_callout_size(ann.label)
        t_rect = target_rects[idx]

        if t_rect is None:
            safe_fallback = _find_safe_viewport_candidate(
                None,
                cw,
                ch,
                viewport_w,
                viewport_h,
                protected_rects,
                active_targets,
                placed_callouts,
                ann.placement,
            )
            if safe_fallback is not None:
                fallback_rect = safe_fallback[1]
            else:
                fallback_rect = _Rect(
                    x=max(8.0, viewport_w - cw - 12.0),
                    y=min(max(8.0, 12.0 + idx * (ch + 8.0)), max(8.0, viewport_h - ch - 8.0)),
                    width=cw,
                    height=ch,
                )
            placed_callouts.append(fallback_rect)
            placements.append(
                {
                    "index": idx,
                    "type": ann.type,
                    "target": ann.target,
                    "label": ann.label,
                    "color": color,
                    "requested_placement": ann.placement,
                    "resolved_placement": "safe-margin-fallback",
                    "target_found": False,
                    "target_rect": None,
                    "callout_rect": fallback_rect.to_dict(),
                    "occludes_protected": any(
                        fallback_rect.intersection_area(pr) > 0 for pr in protected_rects
                    ),
                }
            )
            continue

        candidates = _candidate_callout_rects(
            t_rect, cw, ch, viewport_w, viewport_h, ann.placement
        )
        best_side = candidates[0][0]
        best_rect = candidates[0][1]
        best_score = float("inf")

        for side, cand in candidates:
            score = _score_candidate(
                cand,
                side,
                ann.placement,
                viewport_w,
                viewport_h,
                protected_rects,
                active_targets,
                placed_callouts,
                anchor_target=t_rect,
            )
            if score < best_score:
                best_score = score
                best_side = side
                best_rect = cand

        # If every local candidate collided or overflowed viewport, search safe canvas/margin zones
        if best_score >= _COLLISION_SCORE_THRESHOLD:
            safe_choice = _find_safe_viewport_candidate(
                t_rect,
                cw,
                ch,
                viewport_w,
                viewport_h,
                protected_rects,
                active_targets,
                placed_callouts,
                ann.placement,
            )
            if safe_choice is not None:
                best_side, best_rect = safe_choice
            else:
                # Only clamp into viewport as a last resort when no safe spot exists anywhere
                best_rect = _Rect(
                    x=_clamp_x_to_viewport(best_rect.x, cw, viewport_w, _VIEWPORT_MARGIN),
                    y=_clamp_y_to_viewport(best_rect.y, ch, viewport_h, _VIEWPORT_MARGIN),
                    width=cw,
                    height=ch,
                )

        placed_callouts.append(best_rect)
        placements.append(
            {
                "index": idx,
                "type": ann.type,
                "target": ann.target,
                "label": ann.label,
                "color": color,
                "requested_placement": ann.placement,
                "resolved_placement": best_side,
                "target_found": True,
                "target_rect": t_rect.to_dict(),
                "callout_rect": best_rect.to_dict(),
                "occludes_protected": any(
                    best_rect.intersection_area(pr) > 0 for pr in protected_rects
                ),
            }
        )

    return placements


def _leader_endpoints(target: _Rect, callout: _Rect) -> tuple[float, float, float, float]:
    """Return (x1, y1, x2, y2) from callout edge to target edge."""
    if callout.y2 <= target.y:
        return callout.cx, callout.y2, target.cx, target.y
    if callout.y >= target.y2:
        return callout.cx, callout.y, target.cx, target.y2
    if callout.x2 <= target.x:
        return callout.x2, callout.cy, target.x, target.cy
    if callout.x >= target.x2:
        return callout.x, callout.cy, target.x2, target.cy
    return callout.cx, callout.cy, target.cx, target.cy


def _build_svg_markup(
    placements: list[dict[str, Any]],
    viewport_w: float,
    viewport_h: float,
) -> str:
    """Build deterministic SVG overlay markup for all computed callouts."""
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{int(viewport_w)}" height="{int(viewport_h)}" '
        f'viewBox="0 0 {viewport_w:.1f} {viewport_h:.1f}" '
        f'style="display:block;width:100%;height:100%;">'
    ]

    # Arrow marker definitions per color
    seen_colors: dict[str, str] = {}
    defs: list[str] = ["<defs>"]
    for item in placements:
        color = item["color"]
        if color not in seen_colors:
            marker_id = f"dp-arrow-{len(seen_colors)}"
            seen_colors[color] = marker_id
            defs.append(
                f'<marker id="{marker_id}" markerWidth="10" markerHeight="7" '
                f'refX="9" refY="3.5" orient="auto">'
                f'<polygon points="0 0, 10 3.5, 0 7" fill="{html.escape(color)}" />'
                f"</marker>"
            )
    defs.append("</defs>")
    parts.extend(defs)

    for item in placements:
        color = html.escape(item["color"])
        label = html.escape(item["label"])
        ann_type = item["type"]
        cr_dict = item["callout_rect"]
        cr = _Rect(cr_dict["x"], cr_dict["y"], cr_dict["width"], cr_dict["height"])
        tr_dict = item["target_rect"]

        if tr_dict is not None:
            tr = _Rect(tr_dict["x"], tr_dict["y"], tr_dict["width"], tr_dict["height"])
            if ann_type in ("box", "highlight", "badge"):
                fill_attr = f"{color}22" if ann_type == "highlight" else "none"
                parts.append(
                    f'<rect x="{tr.x - 2:.1f}" y="{tr.y - 2:.1f}" '
                    f'width="{tr.width + 4:.1f}" height="{tr.height + 4:.1f}" '
                    f'rx="6" ry="6" fill="{fill_attr}" '
                    f'stroke="{color}" stroke-width="2.5" />'
                )

            x1, y1, x2, y2 = _leader_endpoints(tr, cr)
            marker_attr = (
                f' marker-end="url(#{seen_colors[item["color"]]})"'
                if ann_type == "arrow"
                else ""
            )
            parts.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                f'stroke="{color}" stroke-width="2.2"{marker_attr} />'
            )

        # Callout pill in safe outside zone
        parts.append(
            f'<rect x="{cr.x:.1f}" y="{cr.y:.1f}" '
            f'width="{cr.width:.1f}" height="{cr.height:.1f}" '
            f'rx="8" ry="8" fill="#0F172A" fill-opacity="0.94" '
            f'stroke="{color}" stroke-width="2" />'
        )
        parts.append(
            f'<text x="{cr.cx:.1f}" y="{cr.cy + 4.5:.1f}" '
            f'fill="#F8FAFC" font-family="Noto Sans CJK SC, Microsoft YaHei, DejaVu Sans, '
            f'sans-serif" font-size="13" font-weight="600" text-anchor="middle">'
            f"{label}</text>"
        )

    parts.append("</svg>")
    return "".join(parts)


def _measure_page_geometry(
    page: Any,
    annotations: list[AnnotationSpec],
    protected_selectors: tuple[str, ...],
) -> tuple[float, float, list[_Rect | None], list[_Rect]]:
    """Measure viewport, target bounding boxes, and protected element bounding boxes."""
    selectors = [ann.target for ann in annotations]
    raw = page.evaluate(
        """(payload) => {
            const isVisible = (el) => {
                if (!el || el.hidden) return false;
                const style = window.getComputedStyle(el);
                if (!style || style.display === 'none' || style.visibility === 'hidden') {
                    return false;
                }
                if (parseFloat(style.opacity || '1') === 0) return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            };
            const toRect = (r) => ({ x: r.left, y: r.top, width: r.width, height: r.height });

            const targets = payload.targets.map((sel) => {
                try {
                    const els = Array.from(document.querySelectorAll(sel));
                    const vis = els.find(isVisible);
                    return vis ? toRect(vis.getBoundingClientRect()) : null;
                } catch (_err) {
                    return null;
                }
            });

            const protectedRects = [];
            for (const sel of payload.protectedSelectors) {
                try {
                    for (const el of document.querySelectorAll(sel)) {
                        if (isVisible(el)) {
                            protectedRects.push(toRect(el.getBoundingClientRect()));
                        }
                    }
                } catch (_err) {
                    // Ignore unsupported selector syntax in querySelectorAll
                }
            }

            return {
                width: window.innerWidth || 1440,
                height: window.innerHeight || 900,
                targets,
                protectedRects,
            };
        }""",
        {
            "targets": selectors,
            "protectedSelectors": list(protected_selectors),
        },
    )

    vw = float(raw["width"])
    vh = float(raw["height"])
    target_rects: list[_Rect | None] = []

    for idx, t in enumerate(raw["targets"]):
        if t is not None:
            target_rects.append(_Rect(t["x"], t["y"], t["width"], t["height"]))
            continue
        # Fallback for Playwright-specific selector expressions (e.g. :has-text)
        box = None
        try:
            box = page.locator(annotations[idx].target).first.bounding_box(timeout=1000)
        except Exception:
            box = None
        if box and box.get("width", 0) > 0 and box.get("height", 0) > 0:
            target_rects.append(_Rect(box["x"], box["y"], box["width"], box["height"]))
        else:
            target_rects.append(None)

    protected_rects: list[_Rect] = []
    seen_protected: set[tuple[float, float, float, float]] = set()
    for r in raw["protectedRects"]:
        rect = _Rect(r["x"], r["y"], r["width"], r["height"])
        if rect.x2 <= 0 or rect.y2 <= 0 or rect.x >= vw or rect.y >= vh:
            continue
        key = (
            round(rect.x, 1),
            round(rect.y, 1),
            round(rect.width, 1),
            round(rect.height, 1),
        )
        if key not in seen_protected:
            seen_protected.add(key)
            protected_rects.append(rect)
    return vw, vh, target_rects, protected_rects


def _composite_offline_with_chromium_sync(
    raw_png_path: Path,
    annotated_png_path: Path,
    annotations: list[AnnotationSpec],
) -> dict[str, Any]:
    """Composite SVG annotations over *raw_png_path* via headless Chromium (zero Pillow)."""
    from playwright.sync_api import sync_playwright

    info = parse_png_info(raw_png_path)
    width = max(1, int(info["width"]))
    height = max(1, int(info["height"]))

    target_rects: list[_Rect | None] = []
    for ann in annotations:
        m = _RECT_HINT_RE.match(ann.target.strip())
        if m:
            target_rects.append(
                _Rect(float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)))
            )
        else:
            target_rects.append(None)

    placements = _compute_non_occluding_placements(
        annotations, target_rects, [], float(width), float(height)
    )
    svg_markup = _build_svg_markup(placements, float(width), float(height))
    b64_png = base64.b64encode(raw_png_path.read_bytes()).decode("ascii")
    html_doc = (
        "<!doctype html><html><body style='margin:0;padding:0;overflow:hidden;background:#000;'>"
        f"<div style='position:relative;width:{width}px;height:{height}px;'>"
        f"<img src='data:image/png;base64,{b64_png}' "
        f"style='display:block;width:{width}px;height:{height}px;' />"
        f"<div id='{OVERLAY_ELEMENT_ID}' "
        "style='position:absolute;inset:0;width:100%;height:100%;pointer-events:none;'>"
        f"{svg_markup}</div></div></body></html>"
    )

    chrome_exe = _find_chrome_executable()
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox"],
    }
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(viewport={"width": width, "height": height})
            page = context.new_page()
            page.set_content(html_doc, wait_until="load")
            page.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
            )
            page.screenshot(path=str(annotated_png_path))
        finally:
            browser.close()

    return {
        "ok": True,
        "mode": "offline_chromium_svg",
        "annotation_count": len(annotations),
        "placements": placements,
        "annotated_path": str(annotated_png_path),
    }


def _composite_offline_with_chromium(
    raw_png_path: Path,
    annotated_png_path: Path,
    annotations: list[AnnotationSpec],
) -> dict[str, Any]:
    """Run offline Chromium compositing safely whether or not an asyncio loop is active."""
    try:
        asyncio.get_running_loop()
        has_running_loop = True
    except RuntimeError:
        has_running_loop = False

    if not has_running_loop:
        return _composite_offline_with_chromium_sync(
            raw_png_path, annotated_png_path, annotations
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            _composite_offline_with_chromium_sync,
            raw_png_path,
            annotated_png_path,
            annotations,
        ).result()


def annotate_screenshot(
    page: Any,
    raw_png_path: Path,
    annotated_png_path: Path,
    annotations: list[AnnotationSpec],
    *,
    protected_selectors: list[str] | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Render non-occluding annotations onto *annotated_png_path* without mutating the page."""
    annotated_png_path.parent.mkdir(parents=True, exist_ok=True)

    if not annotations:
        if not raw_png_path.is_file():
            raise FileNotFoundError(f"Raw PNG does not exist: {raw_png_path}")
        if raw_png_path.resolve() != annotated_png_path.resolve():
            shutil.copyfile(raw_png_path, annotated_png_path)
        return {
            "ok": True,
            "mode": "passthrough",
            "annotation_count": 0,
            "placements": [],
            "annotated_path": str(annotated_png_path),
        }

    if page is None:
        if not raw_png_path.is_file():
            raise FileNotFoundError(f"Raw PNG does not exist: {raw_png_path}")
        return _composite_offline_with_chromium(raw_png_path, annotated_png_path, annotations)

    merged_protected = list(DEFAULT_PROTECTED_SELECTORS)
    if protected_selectors:
        for sel in protected_selectors:
            if sel not in merged_protected:
                merged_protected.append(sel)

    vw, vh, target_rects, protected_rects = _measure_page_geometry(
        page, annotations, tuple(merged_protected)
    )
    placements = _compute_non_occluding_placements(
        annotations, target_rects, protected_rects, vw, vh
    )
    if strict:
        occluding = [p for p in placements if p.get("occludes_protected")]
        if occluding:
            summary = "; ".join(
                f"target={p.get('target')!r} label={p.get('label')!r} rect={p.get('callout_rect')}"
                for p in occluding
            )
            raise ValueError(
                f"Annotation callout placement occluded protected UI elements: {summary}"
            )
    svg_markup = _build_svg_markup(placements, vw, vh)

    try:
        page.evaluate(
            """(payload) => {
                const existing = document.getElementById(payload.id);
                if (existing) existing.remove();
                const host = document.createElement('div');
                host.id = payload.id;
                host.setAttribute('data-docs-pipeline-overlay', 'true');
                host.style.cssText = [
                    'position: fixed',
                    'inset: 0',
                    'width: 100vw',
                    'height: 100vh',
                    'pointer-events: none',
                    'z-index: 2147483647',
                ].join(';');
                host.innerHTML = payload.svg;
                document.body.appendChild(host);
            }""",
            {"id": OVERLAY_ELEMENT_ID, "svg": svg_markup},
        )
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        page.screenshot(path=str(annotated_png_path))
    finally:
        # Always remove temporary overlay so live page stays clean
        with contextlib.suppress(Exception):
            page.evaluate(
                f"() => {{ const el = document.getElementById({json.dumps(OVERLAY_ELEMENT_ID)}); "
                "if (el) el.remove(); }"
            )

    return {
        "ok": True,
        "mode": "live_page_svg",
        "annotation_count": len(annotations),
        "placements": placements,
        "annotated_path": str(annotated_png_path),
    }
