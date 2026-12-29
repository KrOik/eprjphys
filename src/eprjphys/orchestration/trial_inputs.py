"""Resolve intent defaults for read-only field studies and audit the inputs actually used."""

from __future__ import annotations

import math

from eprjphys.core.evidence import evidence_summary, parameter_sources, rail_origins


def dc_inputs(config, intent, terminals, *, intent_source, study=None):
    """Share terminal, temperature and distribution precedence between DC and joint solves."""
    net, src, loads, _, _ = terminals
    rail = intent.get_rail(net)
    study = dict(study or {})
    supplied = intent_source != "auto_draft"
    source = intent_source if supplied else "board_draft"
    origins = rail_origins(intent, net, src, loads, config, from_file=supplied)
    if intent_source == "manual":
        origins = {k: "manual" if v == "intent_file" else v for k, v in origins.items()}
    for key, top, fallback in (
        ("dx_mm", "dx_mm", None),
        ("temp_c", "ambient_temp_c", intent.ambient_temp_c),
        ("gnd_net", "gnd_net", (rail and rail.return_gnd_net) or intent.primary_ground_net()),
    ):
        if key in study or top in config:
            origins[key] = "explicit"
        elif supplied and fallback is not None:
            study[key] = fallback
            origins[key] = source
        else:
            origins[key] = "default"
    # A top-level distribution is an explicit request to replace the whole load map.
    if "sink_weights" in config or "sink_currents" in config:
        for key in ("sink_weights", "sink_currents"):
            study.pop(key, None)
            if key in config:
                study[key] = config[key]
    if "sink_weights" in study or "sink_currents" in study:
        origins["load_split"] = "explicit"
    elif supplied and rail and (rail.sink_weights or rail.sink_currents):
        # A new total current must not silently run at an earlier absolute load.
        if set(loads) != set(rail.load_refs):
            raise ValueError("Provide sink_weights or sink_currents for the changed loads.")
        if rail.sink_currents and "current_a" in config and set(loads) <= rail.sink_currents.keys():
            total = sum(rail.sink_currents.values())
            if total <= 0:
                raise ValueError("Cannot scale an empty intent current distribution.")
            study["sink_currents"] = {
                ref: val * terminals[4] / total for ref, val in rail.sink_currents.items()
            }
            origins["load_split"] = "scaled_intent_currents"
        elif rail.sink_currents:
            study["sink_currents"] = rail.sink_currents
            origins["load_split"] = source
        else:
            study["sink_weights"] = rail.sink_weights
            origins["load_split"] = source
    else:
        origins["load_split"] = "default"
    for key in ("sink_currents", "sink_weights"):
        origins.pop(key, None)
        if key in study:
            values = study[key]
            if not isinstance(values, dict) or not all(
                type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values.values()
            ):
                raise ValueError(f"Use finite nonnegative values for {key}.")
            origins[key] = origins["load_split"]
    absolute = study.get("sink_currents")
    if (
        absolute
        and config.get("current_a") is None
        and (not rail or rail.max_current_a is None or set(loads) <= absolute.keys())
    ):
        terminals = (*terminals[:4], sum(absolute.values()))
        origins["current_a"] = origins["sink_currents"]
    return study, origins, terminals


def joint_inputs(config, intent, terminals, *, intent_source):
    study, origins, terminals = dc_inputs(
        config, intent, terminals, study=config["joint_synthesis"], intent_source=intent_source
    )
    if (
        "pdn" in study
        or "pdn_mask" in (study.get("targets") or {})
        or (isinstance(study.get("budget"), dict) and study["budget"].get("M"))
    ):
        options = study.get("pdn", {})
        if isinstance(options, dict):
            for name in ("source_r_ohm", "source_l_nh", "band_hz", "points"):
                origins[name] = "explicit" if name in options else "default"
    return {**config, "joint_synthesis": study}, origins, terminals


def field_evidence(
    origins, dx_mm, conditions, *, residual=None, rebuild=False, effective_dx_mm=None
):
    """A cached solve provides a residual, never an independent grid/model rebuild."""
    reasons = ["unconfirmed_rail"] if origins.get("rail_confirmed") is False else []
    summary = evidence_summary(
        "virtual_prediction",
        sources=parameter_sources(origins),
        requested_dx_mm=dx_mm,
        effective_dx_mm=effective_dx_mm,
        rebuild="rebuild_required" if rebuild else "not_applicable",
        numerical={"residual": residual},
        reasons=reasons,
    )
    return {
        "input_sources": origins,
        "evaluation_kind": "virtual_prediction",
        "board_modified_on_disk": False,
        "trial_conditions": {**conditions, "dx_mm": effective_dx_mm or dx_mm},
        "evidence_summary": summary,
        "review_required": summary["requires_engineering_review"],
    }


def return_inputs(board, intent, intent_source, config, cfg):
    """Ground-only AC previews have no DC rail current or source/load terminals."""
    from eprjphys.solvers.gnd_decap_helpers import auto_detect_decaps

    supplied = intent is not None and intent_source != "auto_draft"
    origins = {"intent": intent_source if supplied else "board_draft"}
    for key, fallback in (
        ("ambient_temp_c", intent.ambient_temp_c if supplied else None),
        ("gnd_net", intent.primary_ground_net() if supplied else None),
    ):
        if config.get(key) is not None:
            origins[key] = "explicit"
        elif supplied and fallback is not None:
            setattr(cfg, key, fallback)
            origins[key] = intent_source
        else:
            origins[key] = "default"
    origins["dx_mm"] = "explicit" if "dx_mm" in config else "default"
    origins["stackup"] = intent_source if intent and intent.stackup_preset else "board"
    if cfg.include_decaps:
        if cfg.decaps is not None:
            origins["models"] = "explicit"
        elif supplied:
            cfg.decaps = auto_detect_decaps(
                board,
                cfg.gnd_net or "GND",
                [layer.name for layer in board.copper_layers()],
                cfg.default_board_thickness_mm,
                intent=intent,
            )
            origins["models"] = (
                intent_source if intent.models or intent.c_at_bias else "solver_defaults"
            )
        else:
            origins["models"] = "solver_defaults"
    return origins


def attach_inputs(result, origins):
    result["input_sources"] = origins
    reasons = result.setdefault("review_reasons", [])
    if not origins["rail_confirmed"]:
        reasons.append("unconfirmed_rail")
    if any(
        origins[k] in {"board_draft", "default", "inferred"}
        for k in ("source_refs", "sink_refs", "voltage_v", "current_a")
    ):
        reasons.append("inferred_rail_inputs")
    if any(origins.get(k) == "default" for k in ("source_r_ohm", "source_l_nh")):
        reasons.append("default_pdn_source")
    result["review_required"] = bool(reasons)
    if "evidence_summary" in result:
        summary = result["evidence_summary"]
        summary["parameter_sources"] = parameter_sources(origins)
        summary["unconfirmed_assumptions"] = list(
            dict.fromkeys(
                [
                    *reasons,
                    *(
                        k
                        for k, v in summary["parameter_sources"].items()
                        if v not in ("explicit_override", "intent_confirmed")
                    ),
                ]
            )
        )
        if summary["unconfirmed_assumptions"] or summary["review_items"]:
            summary.update(physical_confidence="review_required", requires_engineering_review=True)
        result["review_required"] = summary["requires_engineering_review"]
