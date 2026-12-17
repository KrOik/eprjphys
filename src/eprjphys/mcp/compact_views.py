"""Keep enough evidence to choose or reject a trial when the full result is in ResponseStore."""

from __future__ import annotations

import json

from eprjphys.patching.joint_evidence import target_description


def _pick(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def _size(row):
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _bounded_fields(fields, limit):
    """Avoid returning unbounded load maps or per-patch logs in an otherwise short view."""
    result = dict(fields)
    for key, value in fields.items():
        if isinstance(value, (dict, list, tuple)) and len(value) > limit:
            result[key] = (
                dict(list(value.items())[:limit]) if isinstance(value, dict) else value[:limit]
            )
            result[f"{key}_omitted"] = len(value) - limit
    return result


def _patch(row):
    action = _pick(
        row,
        "patch_id patch_ref kind net layer trace_indices target_object rationale "
        "evidence_flags requires_engineering_review",
    )
    params = row.get("params", {})
    action["params"] = _pick(
        params,
        "trace_index start_mm end_mm x_mm y_mm original_width_mm target_width_mm "
        "drill_mm pad_mm start_layer end_layer refdes action mpn package value original_value "
        "nominal_f effective_f model_source",
    )
    if "routes_mm" in params and "start_mm" not in params:
        points = params["routes_mm"][0]["points"]
        action["params"].update(start_mm=points[0], end_mm=points[-1])
    return action


def _metric_preview(row):
    result = _pick(row, "drop_mv net_drop_mv loss_w residual")
    for band in ("loop", "transfer", "pdn"):
        if band in row:
            values = row[band]
            result[band] = _pick(values, "peak_hz peak_ohm worst_ratio worst_hz")
            result[band]["local_peaks"] = values.get("local_peaks", [])[:1]
    return result


def _evidence(data, limit):
    if "evidence_summary" not in data:
        return {}
    info = dict(data["evidence_summary"])
    items = info["review_items"]
    if len(items) > limit:
        info["review_items"] = sorted(
            items,
            key=lambda x: (
                not x.get("selected_in_winner"),
                "mounting_package_only" not in x.get("evidence_flags", []),
            ),
        )[:limit]
        info["review_items_omitted"] = len(items) - limit
    info["skipped_or_blocked"] = {
        k: v[:limit]
        if isinstance(v, list)
        else dict(list(v.items())[:limit])
        if isinstance(v, dict)
        else v
        for k, v in info.get("skipped_or_blocked", {}).items()
    }
    return {"evidence_summary": info}


def _joint(data, limit):
    result = _pick(
        data,
        "mode net gnd_net current_a voltage_v dx_mm temp_c budget used candidate_count "
        "candidate_kinds targets_met max_target_excess objective baseline_objective delta "
        "regressions saved_mv verification rebuild_required review_required review_reasons "
        "input_sources assumptions",
    )
    for key in ("source_refs", "sink_refs", "blocked_details"):
        if key in data:
            result[key] = data[key][:limit]
            if len(data[key]) > limit:
                result[f"{key}_omitted"] = len(data[key]) - limit
    for key in ("baseline", "after"):
        result[key] = _metric_preview(data[key])
    result["targets"] = {}
    for k, target in data["targets"].items():
        if isinstance(target, list) and len(target) > limit:
            result.setdefault("target_point_counts", {})[k] = len(target)
        else:
            result["targets"][k] = target
    result["blocked"] = dict(list(data["blocked"].items())[:limit])
    result["blocked_count"] = sum(data["blocked"].values())
    result["patches"] = [_patch(p) for p in data["patches"][:limit]]
    if len(data["patches"]) > limit:
        result["patches_omitted"] = len(data["patches"]) - limit
    search = data["search"]
    result["search"] = _pick(
        search,
        "scope shortlisted evaluated_sets certified_optimum certified_minimum",
    )
    unsupported = search["unsupported_sets"]
    result["search"]["unsupported_sets"] = dict(list(unsupported.items())[:limit])
    result["search"]["unsupported_count"] = sum(unsupported.values())
    result["transaction"] = _pick(
        data["transaction"],
        "status geometric_model native_drc native_readback invalidated_models",
    )
    result["budget_summary"] = _pick(data, "budget used candidate_count candidate_kinds")
    result["goal_status"] = {
        **_pick(
            result, "targets target_point_counts targets_met max_target_excess rebuild_required"
        ),
        **_pick(search, "certified_minimum certified_optimum"),
        "verification_status": data["verification"]["status"],
    }
    result["selected_actions"] = [
        {
            **_pick(p, "patch_id kind net layer requires_engineering_review evidence_flags"),
            "target": target_description(p["params"]),
            "key_params": _pick(p["params"], "target_width_mm pad_mm drill_mm mpn effective_f"),
            "step": step["step"],
            "marginal_saved_mv": step["saved_mv"],
            "marginal_saved_peak_ohm": step["saved_peak_ohm"],
        }
        for p, step in zip(data["patches"][:limit], data["steps"][:limit], strict=True)
    ]
    rows = data["singleton_summaries"]
    result["singleton_count"] = data["singleton_count"]
    highlights = rows[:8]
    for method in ("package_only", "coupled_copper"):
        best = next((r for r in rows if r.get("method") == method), None)
        if best and best not in highlights:
            highlights.append(best)
    result["singleton_highlights"] = [
        _pick(
            r,
            "rank patch_id slot kind target selected_in_winner status reason targets_met "
            "saved_mv saved_peak_ohm objective_gain refdes method power_status ground_status "
            "mounting_esl_nh evidence_flags requires_engineering_review degraded_metrics"
            if limit >= 6
            else "rank patch_id kind status refdes method mounting_esl_nh evidence_flags "
            "requires_engineering_review degraded_metrics saved_mv saved_peak_ohm",
        )
        for r in sorted(highlights, key=lambda r: r["rank"] or 1_000_000)
    ]
    result["singleton_omitted"] = max(0, result["singleton_count"] - len(highlights))
    return result


def _preview(tool, data, limit):
    if data.get("mode") == "joint_synthesis":
        return _joint(data, limit)
    base = _pick(
        data,
        "mode net target_net input_sources review_required review_reasons regressions "
        "trial_conditions before after delta comparison requested_count whatif_status "
        "skipped_patches_count prediction_vs_actual "
        "before_board_fingerprint after_board_fingerprint "
        "board_changed geometry_changed bom_changed recheck_notice",
    )
    for key in ("trial_conditions", "comparison"):
        if isinstance(base.get(key), dict):
            base[key] = _bounded_fields(base[key], limit)
    if tool == "eprjphys_remedy_propose":
        base["patches"] = [_patch(p) for p in data.get("patches", [])[:limit]]
        base["patch_refs"] = data.get("patch_refs", [])[:limit]
        base["patches_omitted"] = data.get("proposed_count", 0) - len(base["patches"])
    elif tool == "eprjphys_remedy_whatif":
        base.update(
            _pick(
                data,
                "complete applied_patches_count injected_vias_count "
                "widened_traces_count added_straps added_route_segments",
            )
        )
        for k in ("applied_patch_ids", "skipped_patches"):
            base[k] = data.get(k, [])[:limit]
        base["skipped_count"] = len(data.get("skipped_patches", []))
        preview = data.get("preview", {})
        base["preview"] = _pick(
            preview,
            "requested legacy_vias_unchecked native_drc native_readback physical_verification",
        )
        base["preview"]["patches"] = [_patch(p) for p in preview.get("patches", [])[:limit]]
        if "pdn_preview" in data:
            pdn = data["pdn_preview"]
            base["pdn_preview"] = {
                **_pick(pdn, "delta band_hz status"),
                **{
                    k: _bounded_fields(
                        _pick(pdn[k], "peak_ohm peak_hz local_peaks copper_r_ohm"), limit
                    )
                    for k in ("before", "after")
                    if k in pdn
                },
            }
    elif tool == "eprjphys_power_solve":
        base.update(
            _pick(data, "dx_mm total_current_a voltage_v dc_checks peak_current_density_a_per_mm2")
        )
        for k in ("source_refs", "sink_refs", "top_hotspots", "editable_targets"):
            base[k] = data.get(k, [])[:limit]
            if len(data.get(k, [])) > limit:
                base[f"{k}_omitted"] = len(data[k]) - limit
    elif data.get("mode") == "dc_via_study":
        base.update(
            _pick(
                data,
                "baseline_drop_mv updated_drop_mv saved_mv saved_pct baseline_loss_w "
                "updated_loss_w residual candidate_count rebuild_required",
            )
        )
    elif data.get("mode") in ("return_study_single", "return_study_sweep"):
        base.update(
            _pick(
                data,
                "gnd_net preview_aggressor_id peak_before_mohm peak_after_mohm peak_saved_mohm "
                "max_residual candidate_count rebuild_required",
            )
        )
        base["frequency_count"] = len(data["frequencies_hz"])
        for name in ("baseline_transfer_mohm", "updated_transfer_mohm"):
            base[f"peak_{name}"] = max(data[name], default=None)
    elif tool == "eprjphys_board_contrast":
        base.update(_pick(data, "before_board after_board counts summary_deltas"))
        rows = data.get("rail_diffs", [])
        base["rail_diffs"] = sorted(rows, key=lambda r: r.get("status") != "regressed")[:limit]
    elif tool != "eprjphys_remedy_outcome":
        return {}
    return base


def build_compact_tool_summary(
    tool_name, payload, *, result_ref, serialized_len, threshold_bytes, summary=None
):
    summary = dict(
        summary or {}, ok=True, result_ref=result_ref, truncated=True, stored_chars=serialized_len
    )
    data = payload
    for limit in (12, 6, 3, 1):
        extra = _preview(tool_name, data, limit)
        if not extra:
            return summary
        candidate = {**summary, **extra, **_evidence(data, limit)}
        candidate.update(
            _pick(
                data,
                "evaluation_kind board_modified_on_disk board_ref board_fingerprint "
                "improved_metrics degraded_metrics metrics_comparison",
            )
        )
        paths = {
            k: k
            for k in (
                "patches",
                "singleton_summaries",
                "blocked_details",
                "skipped_patches",
                "pdn_preview",
                "top_hotspots",
                "editable_targets",
                "rail_diffs",
                "evidence_summary",
                "trial_conditions",
                "comparison",
                "applied_patch_ids",
                "injected_vias",
                "existing_via_peak_a",
                "frequencies_hz",
                "per_victim_transfer_mohm",
            )
            if k in data
        }
        if data.get("mode") == "joint_synthesis":
            paths.update(
                baseline_curves="baseline", after_curves="after", steps_redistribution="steps"
            )
        if "preview" in data:
            paths["patches"] = "preview.patches"
        candidate["slice_paths"] = paths
        if _size(candidate) <= threshold_bytes:
            return candidate
    # Pathological names, terminal lists or solver messages can exceed the budget on their
    # own. Retain status and an honest indication of every section moved to the store.
    reduced = _pick(
        candidate,
        "ok result_ref truncated stored_chars mode evaluation_kind board_modified_on_disk "
        "complete whatif_status status targets_met rebuild_required review_required board_changed "
        "geometry_changed bom_changed regressed requested_count "
        "applied_patches_count skipped_patches_count",
    )
    reduced["details_omitted"] = True
    for key in (
        "slice_paths",
        "board_ref",
        "board_fingerprint",
        "net",
        "target_net",
        "prediction_vs_actual",
        "degraded_metrics",
        "improved_metrics",
        "metrics_comparison",
        "evidence_summary",
        "review_reasons",
        "budget_summary",
        "goal_status",
        "selected_actions",
        "singleton_highlights",
        "patch_refs",
        "skipped_patches",
        "baseline",
        "before",
        "after",
        "delta",
        "trial_conditions",
        "integrity_seal",
    ):
        if key in candidate and _size({**reduced, key: candidate[key]}) <= threshold_bytes:
            reduced[key] = candidate[key]
    return reduced
