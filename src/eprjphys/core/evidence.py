"""Facts shared by analysis, virtual trials and saved-board comparisons."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Literal

ParameterProvenance = dict[str, str]
ModelReviewItem = dict[str, Any]
MeshConvergenceState = Literal["roi_refined", "auto_coarsened_unverified", "single_grid_unverified"]


@dataclass(frozen=True, slots=True)
class EvidenceHierarchy:
    geometric_check: str = "skipped"
    same_model_rebuild: str = "not_applicable"
    native_eda_drc: str = "skipped"
    hardware_measurement: str = "not_performed"


@dataclass(frozen=True, slots=True)
class EvidenceSummary:
    evaluation_kind: str
    parameter_sources: ParameterProvenance
    mesh_convergence: dict[str, Any]
    evidence_levels: EvidenceHierarchy
    numerical_consistency: dict[str, Any]
    physical_confidence: str
    requires_engineering_review: bool
    review_items: tuple[ModelReviewItem, ...]
    unconfirmed_assumptions: tuple[str, ...]
    skipped_or_blocked: dict[str, Any]

    def to_compact_dict(self):
        row = asdict(self)
        row["review_items"] = list(self.review_items)
        row["unconfirmed_assumptions"] = list(self.unconfirmed_assumptions)
        return row


def rail_origins(intent, net, source_refs, sink_refs, overrides, *, from_file):
    """Record what was actually used, including incomplete or filtered terminal lists."""
    rail = intent.get_rail(net) if intent else None
    source = "intent_file" if from_file else "board_draft"
    origins = {"intent": source, "rail_confirmed": bool(rail and rail.confirmed)}
    for key, attr, actual in (
        ("source_refs", "source_refs", source_refs),
        ("sink_refs", "load_refs", sink_refs),
        ("current_a", "max_current_a", None),
        ("voltage_v", "nominal_voltage_v", None),
    ):
        value = getattr(rail, attr, None)
        if overrides.get(key) is not None and overrides[key] != []:
            origins[key] = "explicit"
        elif (actual is not None and (not value or set(value) != set(actual))) or (
            key == "voltage_v" and rail and rail.voltage_inferred
        ):
            origins[key] = "inferred"
        else:
            origins[key] = source if value is not None else "default"
    origins["net"] = "explicit" if overrides.get("net") else source
    origins["load_split"] = (
        "explicit"
        if overrides.get("sink_weights") or overrides.get("sink_currents")
        else source
        if rail and (rail.sink_weights or rail.sink_currents)
        else "default"
    )
    explicit_split = any(overrides.get(k) is not None for k in ("sink_currents", "sink_weights"))
    for name in ("sink_currents", "sink_weights"):
        if overrides.get(name):
            origins[name] = "explicit"
        elif not explicit_split and getattr(rail, name, None):
            origins[name] = source
    absolute = (
        overrides.get("sink_currents") if explicit_split else getattr(rail, "sink_currents", None)
    )
    if (
        absolute
        and overrides.get("current_a") is None
        and (getattr(rail, "max_current_a", None) is None or set(sink_refs) <= absolute.keys())
    ):
        origins["current_a"] = origins["sink_currents"]
    origins["temp_c"] = (
        "explicit"
        if overrides.get("ambient_temp_c") is not None
        else source
        if from_file
        else "default"
    )
    origins["stackup"] = (
        "explicit"
        if overrides.get("stackup_preset")
        else source
        if intent and intent.stackup_preset
        else "board"
    )
    origins["models"] = (
        source if intent and (intent.models or intent.c_at_bias) else "solver_defaults"
    )
    return origins


def parameter_sources(origins) -> ParameterProvenance:
    names = {
        "temp_c": "ambient_temp_c",
        "load_split": "sink_distribution",
        "models": "capacitor_models",
    }
    intent_label = "intent_confirmed" if origins.get("rail_confirmed") else "intent_unconfirmed"
    labels = {
        "explicit": "explicit_override",
        "intent_file": intent_label,
        "manual": intent_label,
        "scaled_intent_currents": intent_label,
        "solver_defaults": "default_material",
        "board": "auto_inferred",
    }
    return {
        names.get(key, key): labels.get(origin, "auto_inferred")
        for key, origin in origins.items()
        if key not in ("intent", "rail_confirmed")
    }


def mounting_review(site, *, model_source=None):
    """Distinguish the numeric term used in a model from a known installation inductance."""
    raw = site.mounting or {}
    method = raw.get("method", "unknown")
    flags = []
    if method == "package_only":
        flags.append("mounting_package_only")
    elif method in ("estimated_fanout", "missing_routing_estimate"):
        flags.append("estimated_fanout")
    elif method != "coupled_copper":
        flags.append("unknown_mounting")
    for side in ("power", "ground"):
        status = raw.get(f"{side}_status", "unknown")
        if status == "limited":
            if "fanout_via_count_capped" not in flags:
                flags.append("fanout_via_count_capped")
        elif status != "ok":
            flags.append(f"{side}_fanout_{status}")
    if model_source == "tdk_plot_fit":
        flags.append("nominal_plot_fit_model")
    elif model_source == "heuristic":
        flags.append("heuristic_default_parasitics")
    return {
        "refdes": site.refdes,
        "method": method,
        "power_status": raw.get("power_status", "unknown"),
        "ground_status": raw.get("ground_status", "unknown"),
        "mounting_esl_nh": site.mounting_esl_h * 1e9,
        "evidence_flags": flags,
        "requires_engineering_review": bool(flags),
    }


def evidence_summary(
    kind,
    *,
    sources=None,
    requested_dx_mm=None,
    effective_dx_mm=None,
    refined=False,
    geometry="skipped",
    rebuild="not_applicable",
    numerical=None,
    reviews=(),
    blocked=None,
    reasons=(),
):
    sources = sources or {}
    dx = effective_dx_mm if effective_dx_mm is not None else requested_dx_mm
    state: MeshConvergenceState = "single_grid_unverified"
    if requested_dx_mm and dx and dx > requested_dx_mm * (1 + 1e-8):
        state = "auto_coarsened_unverified"
    elif refined:
        state = "roi_refined"
    assumptions = [
        k
        for k, v in sources.items()
        if v in {"intent_unconfirmed", "auto_inferred", "default_material"}
    ]
    assumptions = tuple(dict.fromkeys([*assumptions, *reasons]))
    required = bool(
        assumptions
        or reviews
        or geometry in {"fail", "partial"}
        or rebuild == "rebuild_required"
        or state == "auto_coarsened_unverified"
    )
    return EvidenceSummary(
        kind,
        sources,
        {"state": state, "requested_dx_mm": requested_dx_mm, "effective_dx_mm": dx},
        EvidenceHierarchy(geometric_check=geometry, same_model_rebuild=rebuild),
        {"scope": "numerical_consistency_within_discretized_model", **(numerical or {})},
        "review_required" if required else "moderate_with_assumptions",
        required,
        tuple(reviews),
        assumptions,
        blocked or {},
    ).to_compact_dict()


_HIGHER_BETTER_FALLBACK: frozenset[str] = frozenset(
    {
        "min_voltage_v",
        "dfm_score",
        "pdn_worst_z_margin_db",
        "switcher_victim_margin_pct",
        "tolerance_stack_worst_margin_mv",
        "min_lane_eye_height_mv",
        "min_lane_sdd21_db",
        "min_lane_pda_height_mv",
        "min_lane_pda_width_ui",
    }
)


def _is_higher_better_metric(name: str) -> bool:
    key = str(name or "")
    if key in _HIGHER_BETTER_FALLBACK:
        return True
    try:
        from eprjphys.vcs.metric_catalog import get_spec

        spec = get_spec(key)
        if spec is not None:
            return spec.polarity == "higher_better"
    except ImportError:
        pass
    base = key.rsplit(".", 1)[-1]
    return base.startswith("min_") or "_margin_" in base or base.endswith("_score")


def compare_metrics(before, after):
    """Classify before->after metric changes respecting metric catalog polarities."""
    comparison, improved, degraded = {}, [], []
    for name, old in before.items():
        new = after.get(name)
        if (
            type(old) not in (int, float)
            or type(new) not in (int, float)
            or not (math.isfinite(old) and math.isfinite(new))
        ):
            continue
        delta = new - old
        comparison[name] = {
            "before": old,
            "after": new,
            "delta": delta,
            "pct_change": delta * 100 / abs(old) if old else None,
        }
        if not math.isclose(old, new, rel_tol=1e-9, abs_tol=1e-12):
            try:
                from eprjphys.vcs.metric_catalog import get_spec

                spec = get_spec(str(name))
                if spec is not None and spec.polarity == "neutral":
                    continue
            except ImportError:
                pass
            better = delta > 0 if _is_higher_better_metric(str(name)) else delta < 0
            (improved if better else degraded).append(name)
    return dict(metrics_comparison=comparison, improved_metrics=improved, degraded_metrics=degraded)


def _grid_shifted(reference, other):
    """Crops may start on different vertices of one lattice. Only sub-cell shifts matter."""
    if not reference or not other or not all("grid_lower_mm" in d for d in (reference, other)):
        return False
    lower, candidate = reference["grid_lower_mm"], other["grid_lower_mm"]
    for coords in (lower, candidate):
        if (
            not isinstance(coords, (list, tuple))
            or len(coords) != 2
            or any(type(x) not in (float, int) or not math.isfinite(x) for x in coords)
        ):
            raise ValueError("Use two finite grid_lower_mm coordinates.")
    for i, key in enumerate(("dx_mm", "dy_mm")):
        pitch = reference.get(key, reference.get("dx_mm"))
        if not pitch or other.get(key, pitch) != pitch:
            continue  # Pitch differences are reported separately.
        steps = (candidate[i] - lower[i]) / pitch
        if not math.isfinite(steps) or abs(steps - round(steps)) > 1e-8:
            return True
    return False


def prediction_vs_actual(
    prediction,
    revision,
    *,
    net,
    actual_mv,
    baseline_mv,
    conditions=None,
    after_conditions=None,
):
    """All deltas are after minus before. Avoid an attainment claim across incompatible runs."""
    if prediction.get("net") and prediction["net"] != net:
        raise ValueError("The expected prediction belongs to a different rail.")
    fingerprint = prediction.get("board_fingerprint")
    if fingerprint and fingerprint != revision.get("before_board_fingerprint"):
        raise ValueError("The expected prediction does not match the saved before-board revision.")
    delta = prediction.get("delta", prediction)
    before = prediction.get("before", prediction.get("baseline", {}))
    mode = prediction.get("mode")
    if not isinstance(delta, dict) or not isinstance(before, dict):
        raise ValueError("Invalid expected delta or baseline.")
    predicted = delta.get("max_drop_mv", delta.get("drop_mv", delta.get("delta_drop_mv")))
    original = before.get("max_drop_mv")
    if mode == "joint_synthesis":
        # Joint drop_mv can also include ground. Compare only the selected power rail.
        original = before["net_drop_mv"][net]
        predicted = prediction["after"]["net_drop_mv"][net] - original
    elif mode == "dc_via_study":
        original = prediction["baseline_drop_mv"]
        predicted = prediction["updated_drop_mv"] - original
    if type(predicted) not in (float, int) or not math.isfinite(predicted):
        raise ValueError("Provide a finite after-minus-before max_drop_mv for this power rail.")
    if original is not None and (type(original) not in (float, int) or not math.isfinite(original)):
        raise ValueError("Provide a finite baseline max_drop_mv.")
    warnings = []
    if not revision.get("board_changed"):
        warnings.append(revision.get("recheck_notice", "unknown_before_snapshot"))
    if prediction.get("whatif_status", "all_applied") != "all_applied":
        warnings.append("incomplete_prediction")
    if mode in ("joint_synthesis", "dc_via_study"):
        warnings.append("different_dc_solver")
    if original is not None and baseline_mv is not None and abs(original - baseline_mv) > 0.001:
        warnings.append("different_baseline")
    given = prediction.get("trial_conditions", prediction)
    if not isinstance(given, dict):
        raise ValueError("Invalid expected trial conditions.")
    for key in (
        "dx_mm",
        "dy_mm",
        "current_a",
        "voltage_v",
        "source_refs",
        "sink_refs",
        "stackup_preset",
        "ambient_temp_c",
        "coupled",
        "sink_currents",
        "sink_weights",
        "device_powers_w",
        "skipped_sinks",
        "mesh_check",
    ):
        if not conditions or key not in conditions:
            continue
        if key in given and given[key] != conditions[key]:
            warnings.append(f"different_{key}")
        if (
            after_conditions
            and key in after_conditions
            and after_conditions[key] != conditions[key]
        ):
            warnings.append(f"changed_between_revisions_{key}")
    if _grid_shifted(conditions, given):
        warnings.append("different_grid_origin")
    if _grid_shifted(conditions, after_conditions):
        warnings.append("changed_between_revisions_grid_origin")
    if actual_mv is None:
        warnings.append("no_matching_rail")
    ratio = actual_mv / predicted if predicted < 0 and not warnings else None
    return {
        "net": net,
        "predicted_delta_drop_mv": predicted,
        "actual_delta_drop_mv": actual_mv,
        "deviation_mv": actual_mv - predicted if actual_mv is not None else None,
        "achievement_ratio": ratio,
        "achievement_pct": 100 * ratio if ratio is not None else None,
        "comparison_warnings": warnings,
        "prediction_source": mode or "supplied_delta",
        "baseline_checked": original is not None and baseline_mv is not None,
    }
