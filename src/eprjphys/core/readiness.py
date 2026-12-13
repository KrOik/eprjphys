"""Repeatable gap IDs. Only inferred net hints may be waived."""

import re

from .capacitor_derating import capacitor_properties
from .intent import PowerIntent
from .interface_profiles import match_interface_profile
from .net_classification import (
    classify_high_speed_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
)


def evaluate_board_readiness(board, intent=None, category="all"):
    if category not in {"all", "impedance", "channel", "power"}:
        raise ValueError("Invalid readiness category")
    intent = (intent or PowerIntent()).with_declared_loads()
    items = []
    dismissed = []

    def add(group, subject, key, hint=False):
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
        )
        reason = intent.dismissed_items.get(uid)
        if hint and isinstance(reason, str) and reason.strip():
            dismissed.append(dict(item, reason=reason.strip()))
        else:
            items.append(item)

    dielectric = [s for s in board.stackup if s.kind == "dielectric"]
    fallback = any("default" in w.lower() and "stackup" in w.lower() for w in board.parse_warnings)
    for key in ("permittivity", "loss_tangent", "thickness_m"):
        if (
            fallback
            or any(key in s.assumed for s in dielectric)
            or not dielectric
            or any(getattr(s, key) is None or getattr(s, key) <= 0 for s in dielectric)
            or any(f"default {key}" in w for w in board.parse_warnings)
        ):
            add("stackup", "board", key)
    nets = (
        set(board.nets)
        | {t.net for t in board.traces}
        | {p.net for p in board.pads}
        | {r.net for r in intent.rails}
    )
    for net in sorted(nets - {""}):
        info = board.nets.get(net)
        cls = board.net_class(net)
        if classify_high_speed_net_name(
            net, board_net_names=nets, marked=bool(info and info.is_high_speed)
        ) or (cls and (cls.interface_profile or cls.target_z0_ohm or cls.target_zdiff_ohm)):
            if not cls or not (cls.target_z0_ohm or cls.target_zdiff_ohm):
                add("impedance", net, "target_ohm", True)
            if not (cls and cls.interface_profile) and not match_interface_profile(net):
                add("channel", net, "interface_profile", True)
        rail = intent.get_rail(net)
        if not rail and (
            is_ground_like_net(net) or not (is_power_or_supply_net(net) or (info and info.is_power))
        ):
            continue
        for key in ("nominal_voltage_v", "max_current_a", "source_refs", "load_refs"):
            if not rail or not getattr(rail, key):
                add("power", net, key, rail is None)
    for comp in sorted(board.components, key=lambda c: c.refdes):
        if comp.dnp or not re.match(r"^C\d", comp.refdes, re.I):
            continue
        kind, volts, _ = capacitor_properties(comp)
        if not volts and (
            kind in {"X5R", "X7R", "Y5V"}
            or (kind == "unknown" and re.search(r"[1-9]\d*\.?\d*\s*[uµμ]", comp.value, re.I))
        ):
            add("power", comp.refdes, "rated_voltage_v")
    report = dict(
        category=category,
        ready=not items,
        missing_count=len(items),
        items=items,
        dismissed=dismissed,
        source="board",
    )
    if intent.auto_inferred:
        report["inference_coverage"] = intent.analysis["inference"].get("coverage", {})
        report["requires_review"] = bool(intent.unconfirmed_count())
    return report
