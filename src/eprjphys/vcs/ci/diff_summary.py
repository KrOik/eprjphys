"""Compact semantic-diff summary, and the minimal diff used when the full module is absent."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.ir import BoardGeometry


def _fallback_semantic_diff(
    base_path: Path, head_path: Path, *, load_board: Callable[[Path], BoardGeometry]
) -> dict[str, Any]:
    """Minimal deterministic diff fallback when `eprjphys.vcs.semantic_diff` is not installed."""
    base_b = load_board(base_path)
    head_b = load_board(head_path)

    base_comps = {c.refdes: c for c in base_b.components if c.refdes}
    head_comps = {c.refdes: c for c in head_b.components if c.refdes}
    removed_comps = sorted(set(base_comps) - set(head_comps))
    added_comps = sorted(set(head_comps) - set(base_comps))

    base_nets = set(base_b.nets)
    head_nets = set(head_b.nets)
    removed_nets = sorted(base_nets - head_nets)
    added_nets = sorted(head_nets - base_nets)

    critical = 0
    high = 0
    medium = 0
    ecn_items: list[dict[str, Any]] = []

    for net in removed_nets:
        is_crit = bool(base_b.nets[net].is_power or base_b.nets[net].is_ground)
        sev = "critical" if is_crit else "high"
        if is_crit:
            critical += 1
        else:
            high += 1
        ecn_items.append(
            {
                "id": f"ECN-NET-REM-{net}",
                "severity": sev,
                "category": "netlist",
                "title": f"Removed net {net}",
                "net": net,
            }
        )

    for ref in removed_comps:
        is_ic = ref.upper().startswith(("U", "IC", "J"))
        sev = "critical" if is_ic else "high"
        if is_ic:
            critical += 1
        else:
            high += 1
        ecn_items.append(
            {
                "id": f"ECN-BOM-REM-{ref}",
                "severity": sev,
                "category": "bom",
                "title": f"Removed component {ref}",
                "refdes": ref,
            }
        )

    for ref in sorted(set(base_comps) & set(head_comps)):
        bc, hc = base_comps[ref], head_comps[ref]
        if bc.footprint != hc.footprint:
            sev = "critical" if ref.upper().startswith(("U", "IC", "J")) else "high"
            if sev == "critical":
                critical += 1
            else:
                high += 1
            ecn_items.append(
                {
                    "id": f"ECN-BOM-FP-{ref}",
                    "severity": sev,
                    "category": "bom",
                    "title": f"Footprint changed on {ref}: {bc.footprint} -> {hc.footprint}",
                    "refdes": ref,
                }
            )
        elif bc.value != hc.value:
            high += 1
            ecn_items.append(
                {
                    "id": f"ECN-BOM-VAL-{ref}",
                    "severity": "high",
                    "category": "bom",
                    "title": f"Value changed on {ref}: {bc.value} -> {hc.value}",
                    "refdes": ref,
                }
            )
        elif math.hypot(hc.x_mm - bc.x_mm, hc.y_mm - bc.y_mm) > 0.2:
            medium += 1
            ecn_items.append(
                {
                    "id": f"ECN-PLC-{ref}",
                    "severity": "medium",
                    "category": "placement",
                    "title": f"Component {ref} moved",
                    "refdes": ref,
                }
            )

    total_changes = len(ecn_items) + len(added_comps) + len(added_nets)
    return {
        "schema_version": "eprjphys/vcs-diff/v1",
        "summary": {
            "total_changes": total_changes,
            "risk_counts": {
                "critical": critical,
                "high": high,
                "medium": medium,
                "low": 0,
            },
            "bom_added": len(added_comps),
            "bom_removed": len(removed_comps),
            "net_added": len(added_nets),
            "net_removed": len(removed_nets),
            "unchanged_canonical": total_changes == 0,
        },
        "ecn_items": ecn_items,
        "physics_attribution": [],
    }


def _compact_semantic_summary(diff_result: Mapping[str, Any]) -> dict[str, Any]:
    try:
        from eprjphys.vcs.semantic_diff import to_ai_summary

        return dict(to_ai_summary(dict(diff_result), top_k=20))
    except Exception:
        summary = dict(diff_result.get("summary") or {})
        ecn_items = list(diff_result.get("ecn_items") or [])[:20]
        return {
            "schema_version": diff_result.get("schema_version", "eprjphys/vcs-diff/v1"),
            "summary": summary,
            "ecn_items": ecn_items,
            "physics_attribution": list(diff_result.get("physics_attribution") or []),
        }
