"""Describe evaluated trials without changing the search, its ranking or transaction payload."""

from __future__ import annotations

from eprjphys.core.evidence import (
    compare_metrics,
    evidence_summary,
    mounting_review,
    parameter_sources,
    rail_origins,
)


def joint_metrics(row):
    values = {"drop_mv": row["drop_mv"], "loss_w": row["loss_w"]}
    for band in ("loop", "transfer", "pdn"):
        if band in row:
            values[f"{band}.peak_ohm"] = row[band]["peak_ohm"]
            if "worst_ratio" in row[band]:
                values[f"{band}.worst_ratio"] = row[band]["worst_ratio"]
            if band == "pdn":
                peaks = row[band]["local_peaks"]
                values["pdn.local_peak_ohm"] = peaks[0]["ohm"] if peaks else 0.0
    return values


def mounting_evidence(fields):
    if not fields.pdn and not fields.ac:
        return {}
    return {
        ref: mounting_review(site)
        for ref, site in fields.caps.items()
        if fields.ac or site.power_net == fields.net
    }


def target_description(params):
    keys = (
        "trace_index",
        "start_mm",
        "end_mm",
        "original_width_mm",
        "target_width_mm",
        "x_mm",
        "y_mm",
        "drill_mm",
        "pad_mm",
        "start_layer",
        "end_layer",
        "refdes",
        "mpn",
        "effective_f",
        "model_source",
        "action",
        "package",
    )
    result = {k: params[k] for k in keys if k in params}
    if params.get("routes_mm") and "start_mm" not in params:
        points = params["routes_mm"][0]["points"]
        result.update(start_mm=points[0], end_mm=points[-1])
    return result


def _singletons(search, selected):
    trials = search.singleton_rows
    # An already feasible baseline short-circuits search. Do not force any extra solves.
    ranked = sorted(
        (i for i, row in trials.items() if isinstance(row, dict)), key=lambda i: search.key((i,))
    )
    order = [*ranked, *(i for i in trials if isinstance(trials[i], str))]
    rows = []
    before = joint_metrics(search.base)
    for i in order[: search.singleton_top_n]:
        item = search.items[i]
        p = item.patch
        info = dict(
            patch_id=p.patch_id,
            slot=item.slot,
            kind=p.kind.value,
            net=p.net,
            layer=p.layer,
            target=target_description(p.params),
            selected_in_winner=p.patch_id in selected,
            evidence_flags=[],
            requires_engineering_review=False,
        )
        info.update(item.evidence_meta)
        trial = trials[i]
        if isinstance(trial, str):
            info.update(
                status="unsupported", reason=trial, rank=None, requires_engineering_review=True
            )
        else:
            excess, _, merit = search.score((i,))
            after = joint_metrics(trial)
            info.update(
                status="evaluated",
                rank=len(rows) + 1,
                objective=merit,
                max_target_excess=excess,
                objective_gain=search.score(())[2] - merit,
                targets_met=excess == 0 if search.targets else None,
                saved_mv=before["drop_mv"] - after["drop_mv"],
                saved_peak_ohm={
                    k: search.base[k]["peak_ohm"] - trial[k]["peak_ohm"]
                    for k in ("loop", "transfer", "pdn")
                    if k in trial
                },
                after=after,
                degraded_metrics=compare_metrics(before, after)["degraded_metrics"],
            )
            if info["degraded_metrics"]:
                info["requires_engineering_review"] = True
        rows.append(info)
    return rows


def add_evidence(result, search, after_mounting, intent, config):
    selected = {p["patch_id"] for p in result["patches"]}
    models = (intent.models or {}).get("capacitors", {}) if intent else {}
    mounting = mounting_evidence(search.fields)
    after_mounting = after_mounting if after_mounting is not None else mounting
    reviews = []
    selected_parts = {}
    for patch in result["patches"]:
        ref = patch["params"].get("refdes")
        if ref:
            selected_parts[ref] = patch
        patch.update(requires_engineering_review=False, evidence_flags=[])
    for ref, info in after_mounting.items():
        patch = selected_parts.get(ref)
        row = {**info, "selected_in_winner": bool(patch)}
        flags = list(info["evidence_flags"])
        if patch:
            source = patch["params"]["model_source"]
            if source == "tdk_plot_fit":
                flags.append("nominal_plot_fit_model")
            patch.update(
                mounting_esl_nh=info["mounting_esl_nh"],
                mounting_method=info["method"],
                evidence_flags=flags,
                requires_engineering_review=True,
            )
            row["mpn"] = patch["params"]["mpn"]
        if ref not in models:
            flags = [*flags, "heuristic_default_parasitics"]
        if mounting.get(ref) != info:
            row["before_mounting"] = mounting.get(ref)
        if flags or patch or "before_mounting" in row:
            row.update(evidence_flags=flags, requires_engineering_review=True)
            reviews.append(row)
    result.update(
        compare_metrics(joint_metrics(result["baseline"]), joint_metrics(result["after"]))
    )
    result["delta"] = {k: row["delta"] for k, row in result["metrics_comparison"].items()}
    reasons = []
    if any(
        x["requires_engineering_review"] for x in (*mounting.values(), *after_mounting.values())
    ):
        reasons.append("incomplete_mounting")
    if result["degraded_metrics"]:
        reasons.append("metric_regression")
    if search.rejected:
        reasons.append("unsupported_sets")
    if result["targets_met"] is False:
        reasons.append("targets_not_met")
    if selected_parts:
        reasons.append("confirm_bom_and_model")
    result.update(
        evaluation_kind="virtual_prediction",
        board_modified_on_disk=False,
        review_reasons=reasons,
        blocked_details=search.pool.blocked_details,
        singleton_summaries=_singletons(search, selected),
        singleton_count=len(search.singleton_rows),
    )
    verified = result["verification"]
    # The lower-level Python entry point receives explicit terminals. The HTTP/MCP bridge
    # subsequently replaces these labels with the origin of each resolved terminal.
    net, src, sinks, volts, amps = search.fields.terminals
    sources = rail_origins(
        intent,
        net,
        src,
        sinks,
        dict(
            net=net,
            source_refs=src,
            sink_refs=sinks,
            voltage_v=volts,
            current_a=amps,
            sink_currents=config.get("sink_currents"),
            sink_weights=config.get("sink_weights"),
            ambient_temp_c=config.get("temp_c"),
        ),
        from_file=intent is not None,
    )
    sources.update(
        temp_c="explicit" if "temp_c" in config else "default",
        dx_mm="explicit" if "dx_mm" in config else "default",
        gnd_net="explicit" if "gnd_net" in config else "default",
        load_split="explicit"
        if config.get("sink_currents") or config.get("sink_weights")
        else "default",
    )
    for key in ("sink_currents", "sink_weights"):
        if key not in config:
            sources.pop(key, None)
    result["trial_conditions"] = {
        "source_refs": sorted(src),
        "sink_refs": sorted(sinks),
        "current_a": amps,
        "voltage_v": volts,
        "ambient_temp_c": result["temp_c"],
        "dx_mm": result["dx_mm"],
        "stackup_preset": search.fields.board.stackup_preset,
        "sink_currents": config.get("sink_currents"),
        "sink_weights": config.get("sink_weights"),
        "coupled": False,
    }
    summary = evidence_summary(
        "virtual_prediction",
        sources=parameter_sources(sources),
        requested_dx_mm=result["dx_mm"],
        geometry="pass" if selected else "skipped",
        rebuild="pass" if verified["status"] == "passed" else "not_applicable",
        numerical=verified,
        reviews=reviews,
        reasons=reasons,
        blocked={"blocked": result["blocked"], "unsupported_sets": dict(search.rejected)},
    )
    result["evidence_summary"] = summary
    result["review_required"] = summary["requires_engineering_review"]
