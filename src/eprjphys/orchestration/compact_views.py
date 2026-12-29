"""Keep enough evidence to choose or reject a trial when full results spill to artifacts."""

from __future__ import annotations

import json

from eprjphys.core.query_index import compact_titles


def _pick(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def _size(row):
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


_AUDIT_KEYS = frozenset({
    "board_fingerprint", "before_board_fingerprint", "after_board_fingerprint",
    "geometry_hash", "before_geometry_hash", "after_geometry_hash",
    "content_hash", "pinout_ref",
})


def model_view(result):
    """Keep audit identities on the server and continuation handles at the tail."""
    first = _pick(result, "ok board_name project_name evaluation_kind board_modified_on_disk")
    last = _pick(result, "board_ref patch_ref page_ref result_ref")
    body = {
        k: v for k, v in result.items()
        if k not in _AUDIT_KEYS and k not in first and k not in last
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
        k: v for k, v in data["summary"].items()
        if type(v) in (int, float, bool) or k == "mode"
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
            "Omit --summary for the full report." if cli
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
            findings[index], "code severity refdes nets layer at_mm message fix",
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
        part, "refdes layer xy_mm angle_deg hull_bounds_mm edge hull_overlaps",
    )
    row["pad_count"] = len(part["pads"])
    row["pads"] = [[p["pad"], p["net"], *p["xy_mm"]] for p in part["pads"][:limit]]
    row["nearby_counts"] = {k: v["count"] for k, v in sorted(part["nearby"].items())}
    row["contact_count"] = part["same_net_contacts"]["count"]
    for kind in ("neighbors", "copper_flags", "keepout_intersections"):
        group = part[kind]
        if group["count"]:
            row[kind] = {"count": group["count"], "items": group["items"][:min(limit, 2)]}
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
                    pair["copper_path"], "status length_mm layer_changes sparse",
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
        view[key] = [_pick(r, "pad kind index other_pad") for r in records[:min(2, limit)]]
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
        basis=check["basis"], columns=columns,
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
        target["components_omitted"] = (
            len(target.pop("components")) + target.get("components_omitted", 0)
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


_WRITE_RECEIPT_SCALAR_KEYS = (
    "ok",
    "status",
    "apply_status",
    "applied",
    "committed",
    "passed",
    "created",
    "updated",
    "deleted",
    "reused",
    "dry_run",
    "retry_safe",
    "execution_state",
    "attempts",
    "exit_code",
    "patch_count",
    "proposed_count",
    "applied_count",
    "rolled_back_count",
    "failed_count",
    "commit_id",
    "report_id",
    "run_id",
    "plan_id",
    "branch",
    "tag",
    "board_ref",
    "error_code",
)


def _compact_receipt_scalar(value):
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        return stripped if len(stripped) <= 64 else stripped[:61] + "..."
    return None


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


def write_outcome_receipt(tool, data):
    """Extract a compact write-outcome receipt for any non-read-only tool spill."""
    if not isinstance(data, dict):
        return {"ok": True}
    specialized = patch_write_receipt(tool, data)
    if specialized:
        return specialized

    receipt = {}
    for key in _WRITE_RECEIPT_SCALAR_KEYS:
        if key not in data:
            continue
        compact_val = _compact_receipt_scalar(data[key])
        if compact_val is not None:
            receipt[key] = compact_val

    tx = data.get("transaction")
    if isinstance(tx, dict):
        tx_summary = {}
        for key in ("status", "new_errors", "rollback_verified", "editor_rollback"):
            if key in tx:
                compact_val = _compact_receipt_scalar(tx[key])
                if compact_val is not None:
                    tx_summary[key] = compact_val
        if isinstance(tx.get("applied_ids"), list):
            tx_summary["applied_count"] = len(tx["applied_ids"])
        if isinstance(tx.get("pruned_ids"), list):
            tx_summary["pruned_count"] = len(tx["pruned_ids"])
        if tx_summary:
            receipt["transaction"] = tx_summary

    if not receipt:
        receipt["ok"] = bool(data.get("ok", True))
    return receipt
