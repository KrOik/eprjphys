"""Compact AI summary, Markdown ECN, and CSV renderers for semantic PCB diffs."""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Mapping
from typing import Any

from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    maybe_encode_zero_width_token,
    maybe_weave_text_watermark,
    strip_text_watermark,
)
from eprjphys.vcs.semantic_diff_geometry import SCHEMA_DIFF_V1
from eprjphys.version import __version__


def _build_ecn_watermark_payload(*, surface: str) -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface=surface,
        carrier="unicode_zw",
        install_fp=install_fp,
        build_stamp=__version__,
    )


def _format_summary_headline(summary: Mapping[str, Any]) -> str:
    total = int(summary.get("total_changes", 0) or 0)
    if total == 0:
        return "No engineering changes detected (canonical match)."
    risks = summary.get("risk_counts") or {}
    parts = [
        f"{risks.get(sev, 0)} {sev}"
        for sev in ("critical", "high", "medium", "low")
        if int(risks.get(sev, 0) or 0) > 0
    ]
    risk_text = f" ({', '.join(parts)})" if parts else ""
    return (
        f"{total} change(s){risk_text}: "
        f"BOM +{summary.get('bom_added', 0)}/-{summary.get('bom_removed', 0)}"
        f"/~{summary.get('bom_modified', 0)}, "
        f"moves {summary.get('placement_moved', 0)}, "
        f"netlist +{summary.get('net_added', 0)}/-{summary.get('net_removed', 0)}"
        f"/~{summary.get('pin_reassignments', 0)}, "
        f"geometry +{summary.get('geometry_added', 0)}/-{summary.get('geometry_removed', 0)}"
        f"/~{summary.get('geometry_modified', 0)}."
    )


def to_ai_summary(
    diff_result: Mapping[str, Any],
    *,
    top_k: int = 20,
) -> dict[str, Any]:
    """Return a compact, low-token JSON-safe summary stripping raw geometry arrays."""
    limit = max(1, int(top_k))
    ecn_items = list(diff_result.get("ecn_items") or [])
    physics_attr = list(diff_result.get("physics_attribution") or [])

    layer_summary: dict[str, dict[str, int]] = {}
    for layer_name, ldiff in sorted((diff_result.get("layer_diff") or {}).items()):
        if not isinstance(ldiff, Mapping):
            continue
        counts: dict[str, int] = {}
        for kind in ("traces", "vias", "pads", "pours", "keepouts"):
            kmap = ldiff.get(kind)
            if not isinstance(kmap, Mapping):
                continue
            a = len(kmap.get("added") or [])
            r = len(kmap.get("removed") or [])
            m = len(kmap.get("modified") or [])
            if a or r or m:
                counts[f"{kind}_added"] = a
                counts[f"{kind}_removed"] = r
                counts[f"{kind}_modified"] = m
        if counts:
            layer_summary[layer_name] = counts

    cat_counts = Counter(str(e.get("category") or "other") for e in ecn_items)
    summary = diff_result.get("summary") or {}
    bom_diff = diff_result.get("bom_diff") or {}
    netlist_diff = diff_result.get("netlist_diff") or {}
    placement = list(diff_result.get("placement_diff") or [])

    out: dict[str, Any] = {
        "schema_version": diff_result.get("schema_version", SCHEMA_DIFF_V1),
        "headline": _format_summary_headline(summary),
        "base_meta": diff_result.get("base_meta", {}),
        "head_meta": diff_result.get("head_meta", {}),
        "summary": summary,
        "category_counts": dict(sorted(cat_counts.items())),
        "stackup_diff": diff_result.get("stackup_diff", {}),
        "layer_diff_summary": layer_summary,
        "bom_diff": {
            "added": [
                {
                    "refdes": c.get("refdes"),
                    "value": c.get("value"),
                    "footprint": c.get("footprint"),
                    "bbox_mm": c.get("bbox_mm"),
                    **(
                        {"instance_location": c["instance_location"]}
                        if c.get("instance_location")
                        else {}
                    ),
                }
                for c in (bom_diff.get("added") or [])[:limit]
            ],
            "removed": [
                {
                    "refdes": c.get("refdes"),
                    "value": c.get("value"),
                    "footprint": c.get("footprint"),
                    "bbox_mm": c.get("bbox_mm"),
                    **(
                        {"instance_location": c["instance_location"]}
                        if c.get("instance_location")
                        else {}
                    ),
                }
                for c in (bom_diff.get("removed") or [])[:limit]
            ],
            "modified": [
                {
                    "refdes": c.get("refdes"),
                    "fields": c.get("fields"),
                    "bbox_mm": c.get("bbox_mm"),
                    **(
                        {"instance_location": c["instance_location"]}
                        if c.get("instance_location")
                        else {}
                    ),
                }
                for c in (bom_diff.get("modified") or [])[:limit]
            ],
        },
        "placement_diff": placement[:limit],
        "netlist_diff": {
            "added_nets": list(netlist_diff.get("added_nets") or [])[:limit],
            "removed_nets": list(netlist_diff.get("removed_nets") or [])[:limit],
            "pin_reassignments": list(netlist_diff.get("pin_reassignments") or [])[:limit],
        },
        "ecn_items": ecn_items[:limit],
        "physics_attribution": physics_attr[:limit],
    }
    if len(ecn_items) > limit:
        out["ecn_items_omitted"] = len(ecn_items) - limit
    if len(physics_attr) > limit:
        out["physics_attribution_omitted"] = len(physics_attr) - limit
    if diff_result.get("physics_verdict"):
        out["physics_verdict"] = diff_result["physics_verdict"]
    return out


def _md_esc(text: Any) -> str:
    raw = str(text if text is not None else "-")
    return (
        raw.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def render_ecn_markdown(diff_result: Mapping[str, Any], *, max_rows: int = 50) -> str:
    """Render a deterministic GitHub-Flavored Markdown Engineering Change Notice (ECN)."""
    summary = diff_result.get("summary") or {}
    risks = summary.get("risk_counts") or {}
    base_meta = diff_result.get("base_meta") or {}
    head_meta = diff_result.get("head_meta") or {}
    base_name = _md_esc(base_meta.get("name") or base_meta.get("source_path") or "Base")
    head_name = _md_esc(head_meta.get("name") or head_meta.get("source_path") or "Head")

    bom_col = (
        f"+{summary.get('bom_added', 0)} / -{summary.get('bom_removed', 0)} "
        f"/ ~{summary.get('bom_modified', 0)}"
    )
    net_col = (
        f"+{summary.get('net_added', 0)} / -{summary.get('net_removed', 0)} "
        f"/ ~{summary.get('pin_reassignments', 0)}"
    )
    geo_col = (
        f"+{summary.get('geometry_added', 0)} / -{summary.get('geometry_removed', 0)} "
        f"/ ~{summary.get('geometry_modified', 0)}"
    )
    lines: list[str] = [
        f"## Hardware ECN Semantic Diff: `{base_name}` -> `{head_name}`",
        "",
        (
            "| Total Changes | Critical | High | Medium | Low | BOM (+/-/~) "
            "| Moves | Netlist (+/-/~) | Geometry (+/-/~) |"
        ),
        "|---:|---:|---:|---:|---:|---|---:|---|---|",
        (
            f"| {summary.get('total_changes', 0)} "
            f"| {risks.get('critical', 0)} "
            f"| {risks.get('high', 0)} "
            f"| {risks.get('medium', 0)} "
            f"| {risks.get('low', 0)} "
            f"| {bom_col} "
            f"| {summary.get('placement_moved', 0)} "
            f"| {net_col} "
            f"| {geo_col} |"
        ),
        "",
    ]

    ecn_items = list(diff_result.get("ecn_items") or [])
    if ecn_items:
        cat_counts = Counter(str(item.get("category") or "other") for item in ecn_items)
        breakdown = ", ".join(f"{cat}: {cnt}" for cat, cnt in sorted(cat_counts.items()))
        lines.extend([f"**Summary:** {_md_esc(breakdown)}", ""])

    lines.append("### ECN Risk Items")
    lines.append("")
    if ecn_items:
        lines.extend(
            [
                "| ID | Severity | Category | Target | Title | Detail | BBox (mm) |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for item in ecn_items[:max_rows]:
            target = item.get("refdes") or item.get("net") or item.get("layer") or "-"
            bbox = item.get("bbox_mm")
            bbox_str = (
                f"[{bbox[0]:.2f}, {bbox[1]:.2f}, {bbox[2]:.2f}, {bbox[3]:.2f}]"
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                else "-"
            )
            lines.append(
                f"| `{_md_esc(item.get('id'))}` | **{str(item.get('severity', '')).upper()}** "
                f"| {_md_esc(item.get('category'))} | `{_md_esc(target)}` "
                f"| {_md_esc(item.get('title'))} | {_md_esc(item.get('detail'))} | `{bbox_str}` |"
            )
        if len(ecn_items) > max_rows:
            lines.extend(["", f"_{len(ecn_items) - max_rows} additional ECN item(s) omitted._"])
    else:
        lines.append("_No engineering changes detected (canonical match)._")

    physics_attr = list(diff_result.get("physics_attribution") or [])
    if physics_attr:
        lines.extend(["", "### Physics-Attributed Regressions & Deltas", ""])
        lines.extend(
            [
                "| Metric | Target | Base | Head | Delta | Status | Suspected ECN Causes |",
                "|---|---|---:|---:|---:|---|---|",
            ]
        )
        for attr in physics_attr:
            causes = attr.get("suspected_causes") or []
            cause_str = (
                ", ".join(f"`{c.get('ecn_id')}` ({c.get('title')})" for c in causes[:3])
                if causes
                else "-"
            )
            raw_unit = attr.get("unit")
            unit = f" {raw_unit}" if raw_unit and raw_unit != "count" else ""
            lines.append(
                f"| {_md_esc(attr.get('metric'))}{unit} | `{_md_esc(attr.get('target'))}` "
                f"| {_md_esc(attr.get('base_value'))} | {_md_esc(attr.get('head_value'))} "
                f"| {_md_esc(attr.get('delta'))} | **{str(attr.get('status', '')).upper()}** "
                f"| {_md_esc(cause_str)} |"
            )

    rendered = "\n".join(lines) + "\n"
    return maybe_weave_text_watermark(rendered, surface="cli", build_stamp=__version__)


def render_ecn_csv(diff_result: Mapping[str, Any]) -> str:
    """Render ECN items as deterministic RFC 4180 CSV with safe text-cell EPWM v1 watermark."""
    buf = io.StringIO()
    fieldnames = [
        "id",
        "severity",
        "category",
        "title",
        "detail",
        "refdes",
        "net",
        "layer",
        "base_value",
        "head_value",
        "bbox_mm",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    ecn_items = list(diff_result.get("ecn_items") or [])
    zw_token = (
        maybe_encode_zero_width_token(surface="visual_diff", build_stamp=__version__)
        if ecn_items
        else ""
    )
    anchored = 0
    max_anchors = 4
    for idx, item in enumerate(ecn_items):
        bbox = item.get("bbox_mm")
        bbox_str = (
            ",".join(f"{float(v):.3f}" for v in bbox)
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4
            else ""
        )
        title_val = str(item.get("title") or "")
        detail_val = str(item.get("detail") or "")
        if zw_token and anchored < max_anchors:
            if detail_val.strip():
                detail_val = strip_text_watermark(detail_val) + zw_token
                anchored += 1
            elif title_val.strip():
                title_val = strip_text_watermark(title_val) + zw_token
                anchored += 1
            elif idx == len(ecn_items) - 1 and anchored == 0:
                detail_val = zw_token
                anchored += 1
        writer.writerow(
            {
                "id": item.get("id") or "",
                "severity": item.get("severity") or "",
                "category": item.get("category") or "",
                "title": title_val,
                "detail": detail_val,
                "refdes": item.get("refdes") or "",
                "net": item.get("net") or "",
                "layer": item.get("layer") or "",
                "base_value": "" if item.get("base_value") is None else str(item.get("base_value")),
                "head_value": "" if item.get("head_value") is None else str(item.get("head_value")),
                "bbox_mm": bbox_str,
            }
        )
    return buf.getvalue()


__all__ = [
    "_build_ecn_watermark_payload",
    "_format_summary_headline",
    "_md_esc",
    "render_ecn_csv",
    "render_ecn_markdown",
    "to_ai_summary",
]
