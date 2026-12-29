"""Physics-attributed regression joins (`semantic_diff` x `report.board_diff`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.core.payload import PREC_MV, PREC_TEMP_C
from eprjphys.vcs.semantic_diff_geometry import (
    _GROUND_NET_RE,
    _SEVERITY_RANK,
    _bbox_distance,
    _norm_net,
    _norm_str,
    _q,
    _q_opt,
    _union_bbox,
)


def _build_refdes_to_nets(semantic_diff: Mapping[str, Any]) -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    for geom_key in ("head_geometry", "base_geometry"):
        geom = semantic_diff.get(geom_key)
        if not isinstance(geom, Mapping):
            continue
        for pad in geom.get("pads") or []:
            if isinstance(pad, Mapping):
                ref = _norm_str(pad.get("refdes"))
                net = _norm_net(pad.get("net"))
                if ref and net:
                    mapping.setdefault(ref, set()).add(net)
    return mapping


def _build_layer_diff_net_bboxes(layer_diff: Mapping[str, Any]) -> dict[str, list[list[float]]]:
    """Pre-index layer_diff bounding boxes by lowercase net name once per join."""
    net_boxes: dict[str, list[list[float]]] = {}
    for ldiff in layer_diff.values():
        if not isinstance(ldiff, Mapping):
            continue
        for kind in ("traces", "vias", "pours", "pads"):
            kmap = ldiff.get(kind)
            if not isinstance(kmap, Mapping):
                continue
            for bucket in ("removed", "modified", "added"):
                for item in kmap.get(bucket) or []:
                    if not isinstance(item, Mapping):
                        continue
                    item_net = _norm_net(item.get("net")).lower()
                    if item_net and isinstance(item.get("bbox_mm"), list):
                        net_boxes.setdefault(item_net, []).append(list(item["bbox_mm"]))
    return net_boxes


def _find_causes_for_target(
    *,
    metric: str,
    target_net: str | None,
    target_bbox: Sequence[float] | None,
    ecn_items: Sequence[Mapping[str, Any]],
    refdes_to_nets: Mapping[str, set[str]],
    layer_diff: Mapping[str, Any],
    _layer_net_bboxes: Mapping[str, list[list[float]]] | None = None,
    _refdes_to_nets_lower: Mapping[str, set[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[float] | None]:
    norm_target = (target_net or "").strip().lower()
    scored: list[tuple[int, int, dict[str, Any]]] = []

    for ecn in ecn_items:
        ecn_net = _norm_net(ecn.get("net")).lower()
        ecn_ref = _norm_str(ecn.get("refdes"))
        ecn_cat = _norm_str(ecn.get("category"))
        ecn_bbox = ecn.get("bbox_mm")
        score: int | None = None

        if norm_target and ecn_net == norm_target:
            score = 0
        elif (
            norm_target
            and ecn_ref
            and (
                norm_target in _refdes_to_nets_lower.get(ecn_ref, ())
                if _refdes_to_nets_lower is not None
                else any(n.lower() == norm_target for n in refdes_to_nets.get(ecn_ref, set()))
            )
        ):
            score = 1
        elif ecn_cat in {"stackup", "outline"} and metric in {
            "ir_drop_mv",
            "impedance_violations",
            "impedance_ohm",
            "return_path_crossings",
            "peak_temp_c",
        }:
            score = 2
        elif metric == "return_path_crossings" and (
            (ecn_cat == "pour" and _GROUND_NET_RE.search(_norm_net(ecn.get("net"))))
            or ecn_cat in {"keepout", "routing"}
        ):
            score = 2 if ecn_cat == "pour" else 3
        elif (
            metric in {"impedance_violations", "impedance_ohm"}
            and ecn_cat in {"routing", "pour", "stackup"}
        ) or (metric == "peak_temp_c" and ecn_cat in {"pour", "via", "routing", "placement"}):
            score = 3
        elif (
            target_bbox is not None
            and isinstance(ecn_bbox, (list, tuple))
            and len(ecn_bbox) == 4
            and _bbox_distance(target_bbox, ecn_bbox) <= 5.0
        ):
            score = 4

        if score is not None:
            scored.append((score, _SEVERITY_RANK.get(str(ecn.get("severity")), 9), dict(ecn)))

    scored.sort(key=lambda item: (item[0], item[1], str(item[2].get("id") or "")))

    causes: list[dict[str, Any]] = []
    cause_bboxes: list[list[float]] = []
    seen_ids: set[str] = set()
    for _score, _sev, ecn in scored[:8]:
        eid = str(ecn.get("id") or "")
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        bb = ecn.get("bbox_mm")
        bb_list = list(bb) if isinstance(bb, (list, tuple)) and len(bb) == 4 else None
        if bb_list is not None:
            cause_bboxes.append(bb_list)
        causes.append(
            {
                "ecn_id": eid,
                "title": str(ecn.get("title") or ""),
                "severity": str(ecn.get("severity") or "medium"),
                "bbox_mm": bb_list,
            }
        )

    if not cause_bboxes and norm_target:
        if _layer_net_bboxes is not None:
            cause_bboxes.extend(_layer_net_bboxes.get(norm_target, ()))
        else:
            cause_bboxes.extend(_build_layer_diff_net_bboxes(layer_diff).get(norm_target, ()))

    combined_bbox = (
        list(target_bbox)
        if isinstance(target_bbox, (list, tuple)) and len(target_bbox) == 4
        else _union_bbox(cause_bboxes)
    )
    return causes, combined_bbox


def _normalize_physics_payload(physics_diff: Any) -> dict[str, Any]:
    if physics_diff is None:
        return {}
    if not isinstance(physics_diff, Mapping) and hasattr(physics_diff, "to_compact_dict"):
        return dict(physics_diff.to_compact_dict())
    if not isinstance(physics_diff, Mapping) and hasattr(physics_diff, "to_dict"):
        return dict(physics_diff.to_dict())
    if isinstance(physics_diff, Mapping):
        return dict(physics_diff)
    return {}


def attach_physics_diff(
    semantic_diff: dict[str, Any],
    physics_diff: Any,
) -> dict[str, Any]:
    """Join physics regression deltas (`compute_board_diff` output) with semantic ECN causes."""
    payload = _normalize_physics_payload(physics_diff)
    ecn_items = semantic_diff.get("ecn_items") or []
    layer_diff = semantic_diff.get("layer_diff") or {}
    refdes_to_nets = _build_refdes_to_nets(semantic_diff)
    refdes_to_nets_lower = {k: {n.lower() for n in v} for k, v in refdes_to_nets.items()}
    layer_net_bboxes = _build_layer_diff_net_bboxes(layer_diff)

    attributions: list[dict[str, Any]] = []

    # 1. Per-rail diffs from `rail_diffs` (BoardDiffReport) or `power_rails`
    raw_rails = payload.get("rail_diffs")
    if not isinstance(raw_rails, list):
        raw_rails = payload.get("power_rails")
    if isinstance(raw_rails, list):
        for rail in raw_rails:
            if not isinstance(rail, Mapping):
                continue
            net = _norm_net(rail.get("net") or rail.get("target_net"))
            if not net:
                continue
            status = _norm_str(rail.get("status")) or "unchanged"
            rail_bbox = rail.get("bbox_mm")
            if rail_bbox is None and rail.get("x_mm") is not None and rail.get("y_mm") is not None:
                rx, ry = _q(rail["x_mm"]), _q(rail["y_mm"])
                rail_bbox = [_q(rx - 1.0), _q(ry - 1.0), _q(rx + 1.0), _q(ry + 1.0)]

            causes, bbox = _find_causes_for_target(
                metric="ir_drop_mv",
                target_net=net,
                target_bbox=rail_bbox,
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
                _layer_net_bboxes=layer_net_bboxes,
                _refdes_to_nets_lower=refdes_to_nets_lower,
            )

            # IR drop metric
            b_drop = _q_opt(rail.get("before_drop_mv", rail.get("base_drop_mv")), PREC_MV)
            h_drop = _q_opt(rail.get("after_drop_mv", rail.get("head_drop_mv")), PREC_MV)
            d_drop = _q_opt(rail.get("delta_drop_mv"), PREC_MV)
            if d_drop is None and b_drop is not None and h_drop is not None:
                d_drop = _q(h_drop - b_drop, PREC_MV)
            if b_drop is not None or h_drop is not None:
                drop_status = status
                if d_drop is not None and status == "unchanged":
                    drop_status = (
                        "regressed"
                        if d_drop > 0.0
                        else ("improved" if d_drop < 0.0 else "unchanged")
                    )
                attributions.append(
                    {
                        "metric": "ir_drop_mv",
                        "target": net,
                        "base_value": b_drop,
                        "head_value": h_drop,
                        "delta": d_drop,
                        "unit": "mV",
                        "status": drop_status,
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

            # The same field rise used by the rail view and CI, including unchanged
            # operating points. Absolute peak temperatures remain separate below.
            b_rise = _q_opt(rail.get("before_peak_temp_rise_c"), PREC_TEMP_C)
            h_rise = _q_opt(rail.get("after_peak_temp_rise_c"), PREC_TEMP_C)
            if b_rise is not None or h_rise is not None:
                delta = (
                    _q(h_rise - b_rise, PREC_TEMP_C)
                    if b_rise is not None and h_rise is not None
                    else None
                )
                attributions.append(
                    {
                        "metric": "peak_temp_rise_c",
                        "target": net,
                        "base_value": b_rise,
                        "head_value": h_rise,
                        "delta": delta,
                        "unit": "K",
                        "status": status
                        if delta is None
                        else (
                            "regressed" if delta > 0 else "improved" if delta < 0 else "unchanged"
                        ),
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

            # Peak temperature metric (if changed or regressed)
            b_temp = _q_opt(
                rail.get("before_peak_temp_c", rail.get("base_peak_temp_c")),
                PREC_TEMP_C,
            )
            h_temp = _q_opt(
                rail.get("after_peak_temp_c", rail.get("head_peak_temp_c")),
                PREC_TEMP_C,
            )
            d_temp = _q_opt(rail.get("delta_temp_c"), PREC_TEMP_C)
            if d_temp is None and b_temp is not None and h_temp is not None:
                d_temp = _q(h_temp - b_temp, PREC_TEMP_C)
            if d_temp is not None and abs(d_temp) > 1e-6:
                t_causes, t_bbox = _find_causes_for_target(
                    metric="peak_temp_c",
                    target_net=net,
                    target_bbox=rail_bbox,
                    ecn_items=ecn_items,
                    refdes_to_nets=refdes_to_nets,
                    layer_diff=layer_diff,
                    _layer_net_bboxes=layer_net_bboxes,
                    _refdes_to_nets_lower=refdes_to_nets_lower,
                )
                attributions.append(
                    {
                        "metric": "peak_temp_c",
                        "target": net,
                        "base_value": b_temp,
                        "head_value": h_temp,
                        "delta": d_temp,
                        "unit": "C",
                        "status": "regressed" if d_temp > 0 else "improved",
                        "suspected_causes": t_causes,
                        "bbox_mm": t_bbox,
                    }
                )

            # Overloaded vias delta
            b_ov = rail.get("before_overloaded_vias")
            h_ov = rail.get("after_overloaded_vias")
            if b_ov is not None and h_ov is not None and int(h_ov) != int(b_ov):
                d_ov = int(h_ov) - int(b_ov)
                attributions.append(
                    {
                        "metric": "overloaded_vias",
                        "target": net,
                        "base_value": int(b_ov),
                        "head_value": int(h_ov),
                        "delta": d_ov,
                        "unit": "count",
                        "status": "regressed" if d_ov > 0 else "improved",
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

    # 2. Board-level summary deltas (return-path, impedance, SI channels, crosstalk, PDN, thermal)
    from eprjphys.vcs.metric_catalog import quality_direction

    def _status_from_delta(metric_key: str, d_val: Any) -> str:
        if not isinstance(d_val, (int, float)) or isinstance(d_val, bool):
            return "unchanged"
        qdir = quality_direction(metric_key, d_val)
        if qdir == "degraded":
            return "regressed"
        if qdir == "improved":
            return "improved"
        if (
            metric_key.startswith("min_")
            or "_margin_" in metric_key
            or metric_key.endswith("_score")
        ):
            return "regressed" if d_val < 0 else ("improved" if d_val > 0 else "unchanged")
        return "regressed" if d_val > 0 else ("improved" if d_val < 0 else "unchanged")

    has_per_rail_attributions = bool(attributions)
    per_rail_aggregate_metrics = {
        "worst_max_drop_mv",
        "worst_ir_drop_mv",
        "worst_peak_temp_c",
        "worst_temp_rise_c",
        "total_overloaded_vias",
        "error_rails",
        "warn_rails",
    }
    summary_deltas = payload.get("summary_deltas")
    seen_board_metrics: set[str] = set()
    if isinstance(summary_deltas, list):
        for md in summary_deltas:
            if not isinstance(md, Mapping):
                continue
            mname = _norm_str(md.get("name"))
            mstatus = _norm_str(md.get("status"))
            if not mname or mstatus == "na":
                continue
            if mname == "parse_warnings":
                continue
            if has_per_rail_attributions and mname in per_rail_aggregate_metrics:
                continue
            seen_board_metrics.add(mname)
            eff_status = mstatus or _status_from_delta(mname, md.get("delta"))
            causes, bbox = _find_causes_for_target(
                metric=mname,
                target_net=None,
                target_bbox=None,
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
                _layer_net_bboxes=layer_net_bboxes,
                _refdes_to_nets_lower=refdes_to_nets_lower,
            )
            attributions.append(
                {
                    "metric": mname,
                    "target": "board",
                    "base_value": md.get("before"),
                    "head_value": md.get("after"),
                    "delta": md.get("delta"),
                    "unit": _norm_str(md.get("unit")) or "count",
                    "status": eff_status,
                    "suspected_causes": causes,
                    "bbox_mm": bbox,
                }
            )

    # 3. Direct dict keys (`return_path`, `impedance`, `thermal`)
    for section_key, metric_name, default_unit in (
        ("return_path", "return_path_crossings", "count"),
        ("impedance", "impedance_violations", "count"),
        ("thermal", "peak_temp_c", "C"),
    ):
        sec = payload.get(section_key)
        if isinstance(sec, Mapping) and metric_name not in seen_board_metrics:
            b_val = sec.get("before", sec.get("base_value"))
            h_val = sec.get("after", sec.get("head_value"))
            d_val = sec.get("delta")
            if (
                d_val is None
                and isinstance(b_val, (int, float))
                and isinstance(h_val, (int, float))
            ):
                d_val = _q(float(h_val) - float(b_val), 3)
            target = _norm_str(sec.get("target") or sec.get("net")) or "board"
            m_eff = _norm_str(sec.get("metric")) or metric_name
            status = _norm_str(sec.get("status"))
            if not status and isinstance(d_val, (int, float)):
                status = _status_from_delta(m_eff, d_val)
            causes, bbox = _find_causes_for_target(
                metric=m_eff,
                target_net=None if target == "board" else target,
                target_bbox=sec.get("bbox_mm"),
                ecn_items=ecn_items,
                refdes_to_nets=refdes_to_nets,
                layer_diff=layer_diff,
                _layer_net_bboxes=layer_net_bboxes,
                _refdes_to_nets_lower=refdes_to_nets_lower,
            )
            attributions.append(
                {
                    "metric": m_eff,
                    "target": target,
                    "base_value": b_val,
                    "head_value": h_val,
                    "delta": d_val,
                    "unit": _norm_str(sec.get("unit")) or default_unit,
                    "status": status or "unchanged",
                    "suspected_causes": causes,
                    "bbox_mm": bbox,
                }
            )
        elif isinstance(sec, list):
            for entry in sec:
                if not isinstance(entry, Mapping):
                    continue
                target = _norm_str(entry.get("target") or entry.get("net")) or "board"
                b_val = entry.get("before", entry.get("base_value"))
                h_val = entry.get("after", entry.get("head_value"))
                d_val = entry.get("delta")
                if (
                    d_val is None
                    and isinstance(b_val, (int, float))
                    and isinstance(h_val, (int, float))
                ):
                    d_val = _q(float(h_val) - float(b_val), 3)
                mname = _norm_str(entry.get("metric")) or metric_name
                status = _norm_str(entry.get("status")) or _status_from_delta(mname, d_val)
                causes, bbox = _find_causes_for_target(
                    metric=mname,
                    target_net=None if target == "board" else target,
                    target_bbox=entry.get("bbox_mm"),
                    ecn_items=ecn_items,
                    refdes_to_nets=refdes_to_nets,
                    layer_diff=layer_diff,
                    _layer_net_bboxes=layer_net_bboxes,
                    _refdes_to_nets_lower=refdes_to_nets_lower,
                )
                attributions.append(
                    {
                        "metric": mname,
                        "target": target,
                        "base_value": b_val,
                        "head_value": h_val,
                        "delta": d_val,
                        "unit": _norm_str(entry.get("unit")) or default_unit,
                        "status": status,
                        "suspected_causes": causes,
                        "bbox_mm": bbox,
                    }
                )

    status_rank = {"regressed": 0, "improved": 1, "added": 2, "removed": 3, "unchanged": 4}
    attributions.sort(
        key=lambda a: (
            status_rank.get(str(a["status"]), 9),
            -abs(float(a["delta"])) if isinstance(a["delta"], (int, float)) else 0.0,
            str(a["metric"]),
            str(a["target"]),
        )
    )

    semantic_diff["physics_attribution"] = attributions
    if payload:
        semantic_diff["physics_verdict"] = _norm_str(payload.get("verdict")) or (
            "regressed"
            if any(a["status"] == "regressed" for a in attributions)
            else "improved"
            if any(a["status"] == "improved" for a in attributions)
            else "unchanged"
        )
    return semantic_diff


__all__ = [
    "_build_refdes_to_nets",
    "_find_causes_for_target",
    "_normalize_physics_payload",
    "attach_physics_diff",
]
