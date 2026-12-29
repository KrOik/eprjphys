"""Keep enough evidence to choose or reject a trial when full results spill to artifacts."""

from __future__ import annotations

import json

from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.query_index import compact_titles
from eprjphys.patching.joint_evidence import target_description


def _pick(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def _size(row):
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def compact_error(data):
    """Limit echoed arguments, including the duplicated legacy message, on failure paths."""
    # Also leave room for JSON-RPC's error object and a normal request ID.
    budget = 3840
    try:
        if _size(data) <= budget:
            return data
    except (TypeError, ValueError, UnicodeError):
        # A malformed caller-supplied field should not break error serialization.
        pass
    result = _pick(data, "ok executed retry_safe")
    result["truncated"] = True
    for key in ("error_code", "phase", "error_type", "field", "message", "next_action", "hint"):
        if key in data:
            value = sanitize_error_text(str(data[key]), max_chars=96)
            result[key] = value.encode("utf-8", errors="replace").decode()
    if "error" in data:
        result["error"] = f"{result.get('error_code', 'ERROR')}: {result.get('message', '')}"
    if "details" in data:
        result["details"] = {"truncated": True}
        try:
            if _size(data["details"]) <= 512:
                result["details"] = data["details"]
        except (TypeError, ValueError, UnicodeError):
            pass
    return result


_AUDIT_KEYS = frozenset(
    {
        "board_fingerprint",
        "before_board_fingerprint",
        "after_board_fingerprint",
        "geometry_hash",
        "before_geometry_hash",
        "after_geometry_hash",
        "content_hash",
        "pinout_ref",
    }
)


def model_view(result):
    """Keep audit identities on the server and continuation handles at the tail."""
    first = _pick(result, "ok board_name project_name evaluation_kind board_modified_on_disk")
    last = _pick(result, "board_ref patch_ref page_ref result_ref")
    body = {
        k: v for k, v in result.items() if k not in _AUDIT_KEYS and k not in first and k not in last
    }
    if isinstance(body.get("project_digest"), dict):
        body["project_digest"] = {
            k: v for k, v in body["project_digest"].items() if k not in _AUDIT_KEYS
        }
    if isinstance(body.get("available_keys"), list):
        body["available_keys"] = [k for k in body["available_keys"] if k not in _AUDIT_KEYS]
    return {**first, **body, **last}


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


def compact_gate(data, *, result_ref=None, cli=False, budget=4096):
    """A completed gate can fail. Keep its original verdict and an index into the full report."""
    budget -= _size({"result_ref": result_ref}) if result_ref else (64 if cli else 0)
    out = _pick(
        data,
        "ok gate runnable verdict strict passed min_score min_score_passed pcb_index "
        "board_modified_on_disk",
    )
    if data.get("board_name"):
        out["board_name"] = data["board_name"]
        compact_titles(out)
    out["summary"] = {
        k: v for k, v in data["summary"].items() if type(v) in (int, float, bool) or k == "mode"
    }
    findings = data["findings"]
    out["finding_count"] = len(findings)
    out["truncated"] = True
    if result_ref:
        out["next_action"] = (
            "Use xref_slice on findings with columns, e.g. code, severity, refdes, message."
        )
    else:
        out["details_omitted"] = True
        out["next_action"] = (
            "Omit --summary for the full report."
            if cli
            else "Report exceeds storage capacity. Use CLI or response_detail=full."
        )
    if missing := data.get("unresolved_pads"):
        out["unresolved_pad_count"] = len(missing)
        out["coverage_note"] = "Missing footprint geometry. Inspect unresolved_pads before signoff."
    skipped = data.get("skipped", [])[:2]
    if skipped and _size(skipped) <= budget // 5:
        out["skipped"] = skipped
    counts, examples = {}, []
    for i, row in enumerate(findings):
        code = row["code"]
        counts[code] = counts.get(code, 0) + 1
        if counts[code] == 1 and len(examples) < 6:
            examples.append(i)
    if _size(counts) <= budget // 4:
        out["by_code"] = counts
    # Select one representative per rule in the order of the report.
    samples = []
    for index in examples:
        finding = _pick(
            findings[index],
            "code severity refdes nets layer at_mm message fix",
        )
        entry = {"index": index, **finding}
        if _size({**out, "examples": [*samples, entry]}) > budget:
            entry = {"index": index, **_pick(finding, "code severity at_mm")}
            if _size({**out, "examples": [*samples, entry]}) > budget:
                break
        samples.append(entry)
    if samples:
        out["examples"] = samples
    if result_ref:
        out["result_ref"] = result_ref
    return out


def _probe_component(part, limit):
    row = _pick(
        part,
        "refdes layer xy_mm angle_deg hull_bounds_mm edge hull_overlaps",
    )
    row["pad_count"] = len(part["pads"])
    row["pads"] = [[p["pad"], p["net"], *p["xy_mm"]] for p in part["pads"][:limit]]
    row["nearby_counts"] = {k: v["count"] for k, v in sorted(part["nearby"].items())}
    row["contact_count"] = part["same_net_contacts"]["count"]
    for kind in ("neighbors", "copper_flags", "keepout_intersections"):
        group = part[kind]
        if group["count"]:
            row[kind] = {"count": group["count"], "items": group["items"][: min(limit, 2)]}
    return row


def _reading(value):
    """Keep full solver precision in the stored row, not in the short wire view."""
    return float(f"{value:.9g}")


def _probe_dc(row):
    result = _pick(
        row, "net sources sinks status reason required_grid_cells skipped_sinks excluded_net_pads"
    )
    if row.get("balance"):
        result["balance_passed"] = row["balance"]["passed"]
    if "resistance_mohm" in row:
        result["resistance_mohm"] = _reading(row["resistance_mohm"])
        result["sink_drops_mv"] = {k: _reading(v) for k, v in row["sink_drops_mv"].items()}
    if "mesh_check" in row:
        fine = row["mesh_check"]
        check = _pick(fine, "status reason required_grid_cells")
        for key in ("resistance_mohm", "change_pct"):
            if fine.get(key) is not None:
                check[key] = _reading(fine[key])
        result["mesh_check"] = check
    return result


def _probe_phase(phase, limit, *, minimal=False):
    view = _pick(phase, "total_distance_mm crossing_count excluded_pad_records")
    if "results" in phase:
        view["results"] = [_probe_dc(r) for r in phase["results"][:limit]]
    if "pairs" in phase:
        view["pairs"] = []
        for pair in phase["pairs"][:limit]:
            row = _pick(
                pair,
                "from_pad to_pad from_net to_net distance_mm projected_gap_mm same_assigned_net",
            )
            if "copper_path" in pair:
                row["copper_path"] = _pick(
                    pair["copper_path"],
                    "status length_mm layer_changes sparse",
                )
            view["pairs"].append(row)
    if "components" in phase:
        if minimal:
            view["components"] = [
                _pick(p, "refdes layer xy_mm angle_deg hull_overlaps")
                for p in phase["components"][:limit]
            ]
            view["component_details_omitted"] = True
        else:
            view["components"] = [_probe_component(p, limit) for p in phase["components"][:limit]]
    for name in ("components", "pairs", "results"):
        if name in phase and len(phase[name]) > limit:
            view[name + "_omitted"] = len(phase[name]) - limit
    return view


def _phase_limits(phase):
    """Keep all measured rows before spending space on optional neighborhood details."""
    parts = phase.get("components", [])
    count = max(len(parts), len(phase.get("pairs", [])))
    for cap in (8, 4, 2, 1):
        yield cap, False
        if parts and count > cap // 2:
            yield cap, True


def _bounded_phase(phase, budget):
    # The size of a new proposal must never change which baseline rows are visible.
    for limit, minimal in _phase_limits(phase):
        rows = _probe_phase(phase, limit, minimal=minimal)
        if _size(rows) <= budget:
            return rows
    return {"details_omitted": True}


def _dc_delta(row):
    if row is None:
        return None
    view = dict(
        row,
        resistance_mohm=_reading(row["resistance_mohm"]),
        sink_drops_mv={k: _reading(v) for k, v in row["sink_drops_mv"].items()},
    )
    if "mesh_check" in row:
        view["mesh_check"] = _dc_delta(row["mesh_check"])
    return view


def _probe_delta(delta, limit):
    if isinstance(delta, list):
        return [_dc_delta(row) for row in delta[:limit]]
    view = _bounded_fields(delta, limit)
    for key in ("lost_contacts", "new_contacts"):
        if key not in delta:
            continue
        records = delta[key]
        # A detached track can be important even if many fills also touched this pad.
        view[key] = [_pick(r, "pad kind index other_pad") for r in records[: min(2, limit)]]
        view[key + "_count"] = len(records)
        view.pop(key + "_omitted", None)
    return view


def _dc_comparison(a, b):
    row = _pick(a, "net sources sinks")
    for key, case in (("baseline", a), ("after", b)):
        if case["status"] != "solved" or case.get("excluded_net_pads"):
            row[key] = _pick(case, "status reason required_grid_cells excluded_net_pads")
        if "mesh_check" in case:
            fine = case["mesh_check"]
            check = _pick(fine, "status reason required_grid_cells")
            if fine.get("change_pct") is not None:
                check["change_pct"] = _reading(fine["change_pct"])
            row[key + "_mesh"] = check
    return row


def _comparison_keys(data, limit):
    """Keep rows aligned with their deltas when absolute measurements are omitted."""
    before = data["baseline"]
    if "results" in before:
        return {
            "ports": [
                _dc_comparison(a, b)
                for a, b in zip(
                    before["results"][:limit], data["after"]["results"][:limit], strict=True
                )
            ]
        }
    if "pairs" in before:
        pairs = before["pairs"][:limit]
        return {
            "pair_order": [[p["from_pad"], p["to_pad"]] for p in pairs],
            "pair_nets": [[p["from_net"], p["to_net"]] for p in pairs],
        }
    return {}


def _pose_brief(check, limit):
    parts = check["parts"]
    columns = ["refdes", "dxy_mm", "angle_error_deg", "max_pad_error_mm"]
    brief = dict(
        basis=check["basis"],
        columns=columns,
        rows=[[row[k] for k in columns] for row in parts[:limit]],
    )
    if len(parts) > limit:
        brief["parts_omitted"] = len(parts) - limit
    return brief


def _reuse_pair_keys(view, budget):
    """For larger comparisons the baseline already identifies every pair in order."""
    first = view.get("baseline", {}).get("pairs", [])
    target = view.get("after") or view.get("preview") or {}
    rows = target.get("pairs", [])
    if not rows or len(rows) > len(first):
        return False
    keys = ("from_pad", "to_pad", "from_net", "to_net", "same_assigned_net")
    if any(row[k] != first[i][k] for i, row in enumerate(rows) for k in keys):
        return False
    target["pair_keys"] = "baseline"
    for row in rows:
        for key in keys:
            del row[key]
    if _size(view) <= budget:
        return True
    # Preserve the requested and observed changes. Exact component
    # positions remain available under after.components in the evidence.
    if "after" in view and "components" in target:
        target["components_omitted"] = len(target.pop("components")) + target.get(
            "components_omitted", 0
        )
        target.pop("component_details_omitted", None)
        return _size(view) <= budget
    return False


def compact_probe(data, budget=4096, *, changes_only=False):
    """Stable conditions and baseline first. Handles belong at the end of the MCP reply."""
    base = _pick(
        data, "ok board_name pcb_index board_modified_on_disk evaluation_kind mode conditions"
    )
    if base["conditions"].get("clearance_source") == "board_scalar_estimate":
        base["conditions"] = dict(
            base["conditions"], clearance_mm=_reading(base["conditions"]["clearance_mm"])
        )
    if "components" in data["baseline"] and not changes_only:
        base["pad_columns"] = ["pad", "net", "x_mm", "y_mm"]
    if data.get("parse_warnings"):
        base["warning_count"] = len(data["parse_warnings"])
    if data.get("after_parse_warnings"):
        base["after_warning_count"] = len(data["after_parse_warnings"])
    if data["evaluation_kind"] == "saved_copper_dc":
        base["guidance"] = (
            "Lower DC drop at equal ports, load, mesh and temperature. Check return separately."
        )
    else:
        base["guidance"] = "Shorter XY can help bypass. Check return, contacts and native DRC."
    simultaneous = data.get("mode") == "simultaneous_loads"
    if changes_only:
        base["relative_to"] = "saved_board"
    elif simultaneous:
        # One circuit is indivisible. Give it the available space, even when its
        # list of loads is larger than the usual per-phase allowance.
        base["baseline"] = _probe_phase(data["baseline"], 1)
    else:
        base["baseline"] = _bounded_phase(data["baseline"], budget // 3)
    detail = "changes" if changes_only else "compact"
    levels = ((1, False),) if simultaneous else _phase_limits(data["baseline"])
    for limit, minimal in levels:
        if changes_only and minimal:
            continue
        view = dict(base)
        if changes_only:
            view.update(_comparison_keys(data, limit))
        if "moves" in data:
            view["moves"] = data["moves"][:limit]
            if len(data["moves"]) > limit:
                view["moves_omitted"] = len(data["moves"]) - limit
        if not changes_only:
            for key in ("preview", "after"):
                if key in data:
                    view[key] = _probe_phase(data[key], limit, minimal=minimal)
        if "delta" in data:
            view["delta"] = _probe_delta(data["delta"], limit)
            if isinstance(data["delta"], list) and len(data["delta"]) > limit:
                view["delta_omitted"] = len(data["delta"]) - limit
        if "pose_check" in data:
            view["pose_check"] = _pose_brief(data["pose_check"], limit)
        view.update(_pick(data, "after_board_name after_pcb_index board_changed summary"))
        compact_titles(view)
        view["detail"] = detail
        if _size(view) <= budget or (minimal and _reuse_pair_keys(view, budget)):
            return view
    if simultaneous and not changes_only and "after" in data:
        # Preserve every sink and its delta instead of dropping all terminal
        # evidence, or reporting a subset that looks like a smaller excitation.
        smaller = compact_probe(data, budget - 32, changes_only=True)
        if "delta" in smaller:
            return {**smaller, "details_omitted": True}
    # Preserve failure and risk counts even if a single terminal name overflows.
    overview = _pick(data, "pcb_index after_pcb_index board_changed summary")
    if _size({**base, **overview}) + 64 > budget:
        base = _pick(data, "ok board_modified_on_disk evaluation_kind mode")
    return {**base, **overview, "details_omitted": True, "detail": detail}


def patch_write_receipt(tool, data):
    """Keep the write outcome visible even when candidate geometry spills to an artifact."""
    if tool == "eprjphys_patch_apply_proposal":
        return _pick(
            data,
            "dry_run applied retry_safe apply_status proposed_count applied_count "
            "rolled_back_count failed_count",
        )
    if tool == "eprjphys_patch_apply_stitch":
        receipt = _pick(data, "dry_run applied retry_safe patch_count")
        tx = data.get("transaction")
        if isinstance(tx, dict):
            receipt["transaction"] = {
                **_pick(tx, "status new_errors rollback_verified editor_rollback"),
                "applied_count": len(tx.get("applied_ids", [])),
                "pruned_count": len(tx.get("pruned_ids", [])),
            }
        return receipt
    return {}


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
    if tool in ("eprjphys_patch_propose", "eprjphys_patch_apply_proposal"):
        base["patches"] = [_patch(p) for p in data.get("patches", [])[:limit]]
        base["patch_refs"] = data.get("patch_refs", [])[:limit]
        base["patches_omitted"] = data.get("proposed_count", 0) - len(base["patches"])
    elif tool == "eprjphys_patch_preview":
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
    elif tool == "eprjphys_board_diff":
        base.update(_pick(data, "before_board after_board counts summary_deltas"))
        rows = data.get("rail_diffs", [])
        base["rail_diffs"] = sorted(rows, key=lambda r: r.get("status") != "regressed")[:limit]
    elif tool not in ("eprjphys_patch_compare", "eprjphys_patch_apply_stitch"):
        return {}
    return base


def build_compact_tool_summary(
    tool_name, payload, *, result_ref, serialized_len, threshold_bytes, summary=None
):
    summary = dict(
        summary or {},
        ok=payload.get("ok", True),
        result_ref=result_ref,
        truncated=True,
        stored_chars=serialized_len,
    )
    summary.update(patch_write_receipt(tool_name, payload))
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
        "applied_patches_count skipped_patches_count dry_run applied apply_status proposed_count "
        "applied_count rolled_back_count failed_count patch_count transaction",
    )
    reduced["details_omitted"] = True
    for key in (
        "slice_paths",
        "board_ref",
        "board_fingerprint",
        "summary",
        "conditions",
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
