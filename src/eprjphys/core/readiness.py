"""Repeatable gap IDs. Only inferred net hints may be waived."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .capacitor_derating import assumed_mlcc_rating, capacitor_properties, is_non_mlcc_dielectric
from .component_catalog import (
    lookup_load_spec,
    lookup_regulator_spec,
)
from .intent import PowerIntent
from .interface_profiles import match_interface_profile, match_interface_profile_for_component
from .net_classification import (
    board_high_speed_nets,
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)
from .passive_fields import capacitor_fields
from .stackup_presets import detect_stackup_preset


def evaluate_board_readiness(board, intent=None, category="all"):
    if category not in {"all", "impedance", "channel", "power"}:
        raise ValueError("Invalid readiness category")
    intent = (intent or PowerIntent()).with_declared_loads()
    items: list[dict[str, Any]] = []
    dismissed: list[dict[str, Any]] = []
    suggested_autofill: list[dict[str, Any]] = []
    suggested_keys: set[tuple[str, str, str]] = set()

    comp_map = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    refs_by_net: dict[str, list[str]] = defaultdict(list)
    nets_by_ref: dict[str, set[str]] = defaultdict(set)
    for pad in board.pads:
        if pad.refdes and pad.net and pad.refdes in comp_map:
            if pad.refdes not in refs_by_net[pad.net]:
                refs_by_net[pad.net].append(pad.refdes)
            nets_by_ref[pad.refdes].add(pad.net)

    inf = intent.analysis.get("inference", {}) if isinstance(intent.analysis, dict) else {}
    load_flow_by_net: dict[str, float] = {}
    raw_load_flow = inf.get("load_flow_a") if isinstance(inf, dict) else None
    if isinstance(raw_load_flow, dict):
        for rnet, flow in raw_load_flow.items():
            if isinstance(flow, (int, float)) and flow > 0:
                load_flow_by_net[rnet] = float(flow)
            elif isinstance(flow, dict):
                tot = sum(float(v) for v in flow.values() if isinstance(v, (int, float)) and v > 0)
                if tot > 0:
                    load_flow_by_net[rnet] = tot

    def suggest(
        group: str,
        target: str,
        field: str,
        value: Any,
        source: str,
        confidence: str,
        basis: str,
    ) -> None:
        if category not in ("all", group) and group != "stackup":
            return
        dedup = (group, target, field)
        if dedup in suggested_keys:
            return
        suggested_keys.add(dedup)
        suggested_autofill.append(
            {
                "category": group,
                "target": target,
                "field": field,
                "value": value,
                "source": source,
                "confidence": confidence,
                "basis": basis,
            }
        )

    def add(group, subject, key, hint=False, *, has_suggestion=False):
        if category not in ("all", group) and group != "stackup":
            return
        uid = f"{group}.{key}:{subject}"
        item = dict(
            id=uid,
            category=group,
            subject=subject,
            missing=key,
            source="estimate" if hint else "board",
            dismissible=hint,
            status="needs_confirmation" if has_suggestion else "hard_missing",
        )
        reason = intent.dismissed_items.get(uid)
        if hint and isinstance(reason, str) and reason.strip():
            dismissed.append(dict(item, reason=reason.strip()))
        else:
            items.append(item)

    dielectric = [s for s in board.stackup if s.kind == "dielectric"]
    fallback = any("default" in w.lower() and "stackup" in w.lower() for w in board.parse_warnings)
    stackup_missing_keys = [
        key
        for key in ("permittivity", "loss_tangent", "thickness_m")
        if (
            fallback
            or any(key in s.assumed for s in dielectric)
            or not dielectric
            or any(getattr(s, key) is None or getattr(s, key) <= 0 for s in dielectric)
            or any(f"default {key}" in w for w in board.parse_warnings)
        )
    ]
    stackup_preset_id: str | None = None
    if stackup_missing_keys and board.copper_layers():
        try:
            det = detect_stackup_preset(board)
            if det.preset_id:
                stackup_preset_id = det.preset_id
                det_conf = (
                    det.confidence if det.confidence in {"high", "medium", "low"} else "medium"
                )
                suggest(
                    "stackup",
                    "board",
                    "stackup_preset",
                    det.preset_id,
                    "package_template",
                    det_conf,
                    f"detected {det.inferred_layer_count}L stackup preset {det.preset_id}",
                )
        except Exception:
            stackup_preset_id = None
    for key in stackup_missing_keys:
        add("stackup", "board", key, has_suggestion=stackup_preset_id is not None)

    nets = (
        set(board.nets)
        | {t.net for t in board.traces}
        | {p.net for p in board.pads}
        | {r.net for r in intent.rails}
    )
    fast = board_high_speed_nets(board, nets)
    for net in sorted(nets - {""}):
        info = board.nets.get(net)
        cls = board.net_class(net)
        if net in fast or (
            cls and (cls.interface_profile or cls.target_z0_ohm or cls.target_zdiff_ohm)
        ):
            prof = match_interface_profile(net, getattr(cls, "name", ""))
            prof_source = "interface_profile"
            prof_basis = f"{prof.standard} ({prof.name})" if prof else ""
            if prof is None:
                for ref in sorted(refs_by_net.get(net, ())):
                    comp = comp_map.get(ref)
                    if comp is None:
                        continue
                    c_prof = match_interface_profile_for_component(comp)
                    if c_prof is not None:
                        prof = c_prof
                        prof_source = "datasheet_catalog"
                        prof_basis = (
                            f"{ref} ({comp.value or comp.footprint_name}) -> "
                            f"{c_prof.standard} ({c_prof.name})"
                        )
                        break
            if not cls or not (cls.target_z0_ohm or cls.target_zdiff_ohm):
                has_z_suggestion = prof is not None and bool(
                    prof.target_zdiff_ohm or prof.target_z0_ohm
                )
                if has_z_suggestion and prof is not None:
                    z_field = "target_zdiff_ohm" if prof.target_zdiff_ohm else "target_z0_ohm"
                    z_val = float(prof.target_zdiff_ohm or prof.target_z0_ohm)
                    suggest(
                        "impedance",
                        net,
                        z_field,
                        z_val,
                        prof_source,
                        "high",
                        prof_basis,
                    )
                add("impedance", net, "target_ohm", True, has_suggestion=has_z_suggestion)
            if not (cls and cls.interface_profile):
                if prof is not None:
                    suggest(
                        "channel",
                        net,
                        "interface_profile",
                        prof.name,
                        prof_source,
                        "high",
                        prof_basis,
                    )
                else:
                    add("channel", net, "interface_profile", True, has_suggestion=False)

        rail = intent.get_rail(net)
        if not rail and (
            is_ground_like_net(net) or not (is_power_or_supply_net(net) or (info and info.is_power))
        ):
            continue

        rail_refs = sorted(refs_by_net.get(net, ()))
        for key in ("nominal_voltage_v", "max_current_a", "source_refs", "load_refs"):
            if rail and getattr(rail, key):
                continue
            has_sugg = False
            if key == "nominal_voltage_v":
                v_guess = guess_voltage_from_net_name(net)
                if v_guess is not None and v_guess != 0.0:
                    suggest(
                        "power",
                        net,
                        "nominal_voltage_v",
                        round(float(v_guess), 4),
                        "board_attribute",
                        "high",
                        f"parsed nominal voltage {v_guess:g} V from rail name {net}",
                    )
                    has_sugg = True
            elif key == "max_current_a":
                i_flow = load_flow_by_net.get(net)
                if i_flow is not None and i_flow > 0.0:
                    suggest(
                        "power",
                        net,
                        "max_current_a",
                        round(i_flow, 4),
                        "power_tree_derived",
                        "medium",
                        f"sum of inferred downstream load flow on {net} ({i_flow:.3g} A)",
                    )
                    has_sugg = True
                else:
                    cat_i_sum = 0.0
                    cat_parts: list[str] = []
                    for ref in rail_refs:
                        lspec = lookup_load_spec(component=comp_map[ref])
                        if lspec is None:
                            continue
                        i_val = lspec.params.get("i_typ_a") or lspec.params.get("i_max_a")
                        if isinstance(i_val, (int, float)) and i_val > 0:
                            cat_i_sum += float(i_val)
                            cat_parts.append(f"{ref}:{lspec.canonical_name}")
                    if cat_i_sum > 0.0:
                        suggest(
                            "power",
                            net,
                            "max_current_a",
                            round(cat_i_sum, 4),
                            "datasheet_catalog",
                            "medium",
                            f"datasheet load sum on {net} ({', '.join(cat_parts[:4])})",
                        )
                        has_sugg = True
            elif key == "source_refs":
                reg_refs = [
                    ref
                    for ref in rail_refs
                    if lookup_regulator_spec(component=comp_map[ref]) is not None
                ]
                if reg_refs:
                    suggest(
                        "power",
                        net,
                        "source_refs",
                        reg_refs,
                        "datasheet_catalog",
                        "high",
                        f"datasheet regulator(s) connected to {net}: {', '.join(reg_refs)}",
                    )
                    has_sugg = True
            elif key == "load_refs":
                ld_refs = [
                    ref
                    for ref in rail_refs
                    if lookup_load_spec(component=comp_map[ref]) is not None
                ]
                if ld_refs:
                    suggest(
                        "power",
                        net,
                        "load_refs",
                        ld_refs,
                        "datasheet_catalog",
                        "high",
                        f"datasheet load IC(s) connected to {net}: {', '.join(ld_refs[:6])}",
                    )
                    has_sugg = True
            add("power", net, key, rail is None, has_suggestion=has_sugg)

    for comp in sorted(board.components, key=lambda c: c.refdes):
        if comp.dnp or not re.match(r"^C\d", comp.refdes, re.I):
            continue
        kind, volts, size = capacitor_properties(comp)
        if is_non_mlcc_dielectric(kind):
            continue
        if not volts and (
            kind in {"X5R", "X7R", "Y5V"}
            or (kind == "unknown" and re.search(r"[1-9]\d*\.?\d*\s*[uµμ]", comp.value, re.I))
        ):
            has_cap_sugg = False
            cap_f = capacitor_fields(comp)
            # Infer rated voltage floor only when the capacitor's connected rail voltage is known.
            v_rail: float | None = None
            pwr_net_name = ""
            for cnet in sorted(nets_by_ref.get(comp.refdes, ())):
                if is_ground_like_net(cnet):
                    continue
                r_obj = intent.get_rail(cnet)
                if r_obj and r_obj.nominal_voltage_v:
                    v_rail = abs(float(r_obj.nominal_voltage_v))
                    pwr_net_name = cnet
                    break
                vg = guess_voltage_from_net_name(cnet)
                if vg is not None and vg != 0.0:
                    v_rail = abs(float(vg))
                    pwr_net_name = cnet
                    break
            if v_rail is not None and v_rail > 0.0:
                nom_f = float(cap_f.nominal_f or 1.0e-6)
                r_floor = assumed_mlcc_rating(v_rail, nom_f, size or "")
                suggest(
                    "power",
                    comp.refdes,
                    "rated_voltage_v",
                    round(float(r_floor), 2),
                    "heuristic_default",
                    "low",
                    f"rail {pwr_net_name}={v_rail:g} V, package {size or 'SMD'} MLCC rating floor",
                )
                has_cap_sugg = True
            add("power", comp.refdes, "rated_voltage_v", has_suggestion=has_cap_sugg)

    report = dict(
        category=category,
        ready=not items,
        missing_count=len(items),
        hard_missing_count=sum(1 for i in items if i.get("status") == "hard_missing"),
        needs_confirmation_count=sum(1 for i in items if i.get("status") == "needs_confirmation"),
        items=items,
        dismissed=dismissed,
        suggested_autofill=suggested_autofill,
        source="board",
    )
    if intent.auto_inferred:
        report["inference_coverage"] = intent.analysis["inference"].get("coverage", {})
        report["requires_review"] = bool(intent.unconfirmed_count())
    return report
