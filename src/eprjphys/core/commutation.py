"""Commutation loop = difference between the two switch states, not the DC path."""

from __future__ import annotations

import math

from .copper_paths import CopperPaths


def _admittance(legs, cap):
    """Relative branch current at the edge knee. Never include the common SW leg."""
    omega = 2 * math.pi * 0.35 / 4e-9  # 4 ns default rising edge in Switcher
    length = sum(leg["length_mm"] for leg in legs)
    inductance = cap.get("esl_h", 0.8e-9) + 0.5e-9 * length
    impedance = math.hypot(
        cap.get("esr_ohm", 0.025), omega * inductance - 1 / (omega * cap.get("nominal_f", 1e-7))
    )
    return 1 / max(impedance, 1e-6)


def _nearby(board, net, contact, caps):
    pads = [p for p in board.pads if p.net == net]
    terminals = [(p.x_mm, p.y_mm) for p in pads if p.refdes == contact]
    if not terminals:
        return []
    candidates = set(caps)
    ranked = sorted(
        (min(math.dist((p.x_mm, p.y_mm), t) for t in terminals), p.refdes)
        for p in pads
        if p.refdes in candidates
    )
    return list(dict.fromkeys(ref for distance, ref in ranked if distance <= 20))[:8]


def commutation_paths(board, stage, rails, models):
    """Return complete *directed* branches only. The inductor current is continuous.

    Buck: Cin+ -> high -> SW -> low/rectifier -> Cin-.
    Boost: low -> SW -> rectifier -> Cout+ ; Cout- -> low.
    A packaged synchronous pair has no external copper SW leg.
    """
    caps = {r["net"]: r["decoupling_cap_refs"] for r in rails}
    buck = stage.kind == "buck"
    positive = stage.high_side if buck else stage.terminal
    ret = stage.low_side
    vin = _nearby(board, stage.src, positive if buck else stage.coil, caps.get(stage.src, ()))
    vout = _nearby(board, stage.dst, stage.terminal, caps.get(stage.dst, ()))
    prefix = f"Cin={','.join(vin) or '-'}, Cout={','.join(vout) or '-'}"
    supply = stage.src if buck else stage.dst
    ground = stage.ground_in if buck else stage.ground_out
    candidates = vin if buck else vout
    if not ret:
        return [], f"{prefix}; missing or reversed external rectifier"
    if not candidates:
        return [], f"{prefix}; no local commutation capacitor"
    sw_start, sw_end = (positive, ret) if buck else (ret, positive)
    common = []
    if sw_start != sw_end:
        sw = CopperPaths(board, stage.switch, {sw_start, sw_end}).route(sw_start, sw_end)
        if not sw:
            return [], f"{prefix}; disconnected external commutation leg"
        common = [dict(sw, weight=1.0)]
    # The solver replays routes from the closed branches only. Failed candidates
    # can change the region and visibility graph even when they carry no current.
    # Rebuild on the final contact set so replay checks the very same geometry.
    active = candidates
    while active:
        power_graph = CopperPaths(board, supply, {positive, *active})
        return_graph = CopperPaths(board, ground, {ret, *active})
        branches = []
        for cap in active:
            feed = power_graph.route(cap, positive) if buck else power_graph.route(positive, cap)
            back = return_graph.route(ret, cap) if buck else return_graph.route(cap, ret)
            if not feed or not back:
                continue
            y = _admittance((feed, back), models.get(cap, {}))
            branches.append((feed, dict(back, return_path=True), cap, y))
        if len(branches) == len(active):
            break
        active = [branch[2] for branch in branches]
    if not branches:
        return [], f"{prefix}; no closed copper branch, check filled ground and via spans"
    legs = []
    total = sum(y for _, _, _, y in branches)
    for feed, back, cap, y in branches:
        legs.extend(dict(leg, weight=y / total, branch=cap) for leg in (feed, back))
    via_count = sum(leg["via_count"] for leg in legs if leg["net"] == ground)
    return common + legs, (
        f"{prefix}; {len(branches)}/{len(candidates)} closed HF branches, "
        f"{via_count} ground layer transitions, relative |Y| at 87.5 MHz (0.5 nH/mm)"
    )
