"""100% offline interactive 2D Visual PCB Diff Workbench renderer (EDS v1).

Generates a single-file, zero-external-URL HTML5 + CSS3 + Canvas2D + inline SVG workbench
styled with the unified EprjPhys Design System (EDS) tokens from
``eprjphys.report.design_tokens.EDS_TOKENS_CSS`` and metric semantics from
``eprjphys.vcs.metric_catalog``.

QoR TrendChart SVG helpers live in `visual_diff_sparklines.py` and static HTML/CSS/JS
workbench assets live in `visual_diff_assets.py`; all public symbols stay importable here.
Layering: imports stdlib + ``eprjphys.report.design_tokens`` +
``eprjphys.vcs.{metric_catalog,semantic_diff}``. Never imports ``server``, ``mcp``, or ``cli``.
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    embed_html_watermark,
)
from eprjphys.report.design_tokens import EDS_TOKENS_CSS
from eprjphys.vcs.metric_catalog import CATALOG
from eprjphys.vcs.semantic_diff import render_ecn_csv
from eprjphys.vcs.store_reviews import DEFAULT_REVIEW_CHECKLIST
from eprjphys.vcs.visual_diff_assets import _HTML_TEMPLATE, _WORKBENCH_CSS, _WORKBENCH_JS
from eprjphys.vcs.visual_diff_sparklines import (  # noqa: F401
    _GATE_FOR_METRIC,
    _LEDGER_SKIP_KEYS,
    _METRIC_PRIORITY,
    _direction_style,
    _extract_ledger_series,
    _fmt_num,
    _lookup_gate_threshold,
    _split_condition_segments,
    render_qor_sparklines_svg,
)
from eprjphys.version import __version__

__all__ = [
    "render_qor_sparklines_svg",
    "render_visual_diff_html",
]

_ATTRIBUTION_KEY_MAP: dict[str, str] = {
    "ir_drop_mv": "max_drop_mv",
    "overloaded_vias": "overloaded_vias_count",
}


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


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML ``<script>`` element."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        raw.replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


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


def _normalize_viewer_review_state(
    diff_result: Mapping[str, Any],
    review_state: Mapping[str, Any] | None,
) -> dict[str, Any]:
    base_sha = (
        str((diff_result.get("base_meta") or {}).get("canonical_sha256") or "").strip().lower()
    )
    head_sha = (
        str((diff_result.get("head_meta") or {}).get("canonical_sha256") or "").strip().lower()
    )
    src = review_state if isinstance(review_state, Mapping) else diff_result.get("review_state")
    if not isinstance(src, Mapping):
        src = {}
    raw_cl = src.get("checklist")
    if isinstance(raw_cl, list) and raw_cl:
        checklist = list(raw_cl)
    else:
        checklist = [
            {
                "item_id": item["item_id"],
                "label": item["label"],
                "checked": False,
                "author": "",
                "updated_at_utc": "1970-01-01T00:00:00Z",
            }
            for item in DEFAULT_REVIEW_CHECKLIST
        ]
    return {
        "base_canonical_sha256": str(src.get("base_canonical_sha256") or base_sha).strip().lower(),
        "head_canonical_sha256": str(src.get("head_canonical_sha256") or head_sha).strip().lower(),
        "pins": list(src.get("pins") or []) if isinstance(src.get("pins"), list) else [],
        "ecn_statuses": (
            dict(src.get("ecn_statuses") or {})
            if isinstance(src.get("ecn_statuses"), Mapping)
            else {}
        ),
        "checklist": checklist,
        "signoffs": (
            list(src.get("signoffs") or []) if isinstance(src.get("signoffs"), list) else []
        ),
        "updated_at_utc": str(src.get("updated_at_utc") or "1970-01-01T00:00:00Z"),
    }


_GEOMETRY_PARTITION_KEYS: tuple[str, ...] = (
    "traces",
    "vias",
    "pads",
    "pours",
    "keepouts",
    "components",
    "outline",
)


def _canonical_primitive_key(item: Any) -> str:
    """Canonical JSON key for exact geometry primitive equality."""
    return json.dumps(
        item,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )


def _partition_geometry(
    base_geometry: Mapping[str, Any] | None,
    head_geometry: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Partition base/head geometry into (shared, base_only, head_only) using multiset counts."""
    base_map: Mapping[str, Any] = base_geometry if isinstance(base_geometry, Mapping) else {}
    head_map: Mapping[str, Any] = head_geometry if isinstance(head_geometry, Mapping) else {}

    shared: dict[str, Any] = {}
    base_only: dict[str, Any] = {}
    head_only: dict[str, Any] = {}

    for key in _GEOMETRY_PARTITION_KEYS:
        base_items = list(base_map.get(key) or [])
        head_items = list(head_map.get(key) or [])
        if not base_items and not head_items:
            continue

        head_keys: list[str] = []
        head_counts: dict[str, int] = {}
        for item in head_items:
            ckey = _canonical_primitive_key(item)
            head_keys.append(ckey)
            head_counts[ckey] = head_counts.get(ckey, 0) + 1

        shared_items: list[Any] = []
        base_only_items: list[Any] = []
        shared_counts: dict[str, int] = {}
        for item in base_items:
            ckey = _canonical_primitive_key(item)
            rem = head_counts.get(ckey, 0)
            if rem > 0:
                shared_items.append(item)
                head_counts[ckey] = rem - 1
                shared_counts[ckey] = shared_counts.get(ckey, 0) + 1
            else:
                base_only_items.append(item)

        head_only_items: list[Any] = []
        for item, ckey in zip(head_items, head_keys, strict=True):
            rem = shared_counts.get(ckey, 0)
            if rem > 0:
                shared_counts[ckey] = rem - 1
            else:
                head_only_items.append(item)

        if shared_items:
            shared[key] = shared_items
        if base_only_items:
            base_only[key] = base_only_items
        if head_only_items:
            head_only[key] = head_only_items

    partition_key_set = set(_GEOMETRY_PARTITION_KEYS)
    extra_keys = (set(base_map.keys()) | set(head_map.keys())) - partition_key_set
    for key in sorted(extra_keys):
        in_base = key in base_map
        in_head = key in head_map
        if in_base and in_head and _canonical_primitive_key(
            base_map[key]
        ) == _canonical_primitive_key(head_map[key]):
            shared[key] = base_map[key]
        else:
            if in_base:
                base_only[key] = base_map[key]
            if in_head:
                head_only[key] = head_map[key]

    return shared, base_only, head_only


def _prepare_viewer_data(
    diff_result: Mapping[str, Any],
    *,
    base_label: str,
    head_label: str,
    history_ledger: Sequence[Mapping[str, Any]] | None,
    gates: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
    qor_series: list[dict[str, Any]] | None = None,
    review_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    eff_gates = gates if gates is not None else diff_result.get("gates")
    eff_prov = provenance if provenance is not None else diff_result.get("provenance")
    series = (
        qor_series
        if qor_series is not None
        else _extract_ledger_series(history_ledger, gates=eff_gates)
    )
    shared_geometry, base_only_geometry, head_only_geometry = _partition_geometry(
        diff_result.get("base_geometry"),
        diff_result.get("head_geometry"),
    )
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
        "shared_geometry": shared_geometry,
        "base_only_geometry": base_only_geometry,
        "head_only_geometry": head_only_geometry,
        "ecn_csv": render_ecn_csv(diff_result),
        "qor_series": series,
        "metric_catalog": _catalog_payload(),
        "provenance": eff_prov if isinstance(eff_prov, Mapping) else {},
        "review_state": _normalize_viewer_review_state(diff_result, review_state),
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
    review_state: Mapping[str, Any] | None = None,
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
    physics_verdict = str(diff_result.get("physics_verdict") or "").strip().lower()
    regressed_cnt = sum(1 for a in physics_attr if a.get("status") == "regressed")
    improved_cnt = sum(1 for a in physics_attr if a.get("status") == "improved")
    if regressed_cnt > 0 or physics_verdict in {"regressed", "mixed_regression"}:
        phys_badge_cls = "q-degraded"
        phys_badge_txt = f"▼ 物理退化 {regressed_cnt}" if regressed_cnt > 0 else "▼ 物理退化"
    elif improved_cnt > 0 or physics_verdict == "improved":
        phys_badge_cls = "q-improved"
        phys_badge_txt = f"▲ 物理改善 {improved_cnt}" if improved_cnt > 0 else "▲ 物理改善"
    elif physics_attr or physics_verdict == "unchanged":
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

    # Extract ledger series once and share it between SVG sparklines and embedded JSON.
    qor_series = _extract_ledger_series(history_ledger, gates=eff_gates)
    sparklines_html = render_qor_sparklines_svg(
        history_ledger, gates=eff_gates, series_list=qor_series
    )
    viewer_data = _prepare_viewer_data(
        diff_result,
        base_label=base_label,
        head_label=head_label,
        history_ledger=history_ledger,
        gates=eff_gates,
        provenance=provenance,
        qor_series=qor_series,
        review_state=review_state,
    )
    embedded_json = _safe_json_for_script(viewer_data)
    marker = "\x00EPRJ_PAYLOAD\x00"
    while marker in safe_title or marker in base_rev_txt or marker in head_rev_txt:
        marker += "_"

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
        embedded_json=marker,
        eds_tokens_css=EDS_TOKENS_CSS,
        css=_WORKBENCH_CSS,
        js=_WORKBENCH_JS,
    )
    shell = embed_html_watermark(
        rendered,
        _build_visual_diff_watermark_payload(),
        inject_overlay=True,
        inject_copy_guard=True,
        inject_text_zw=True,
    )
    return shell.replace(marker, embedded_json, 1)
