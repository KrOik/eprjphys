"""Geometry-only surge-order and local high-frequency return checks."""

from __future__ import annotations

import math
import re
from itertools import combinations

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.passive_fields import capacitor_fields
from eprjphys.core.power_components import nets, resistor, supply_pin

from .layout_copper import xy
from .layout_model import ICS, description, pad_key


def loop_area(points):
    """Norm of three projected envelopes; opposite lobes must not cancel.

    The two package links close the loop, not electrically routed PCB arcs.
    For a simple planar loop this equals its area in any orientation.
    """
    areas = []
    for i, j in combinations(range(3), 2):
        line = sh.LineString([(p[i], p[j]) for p in points])
        if line.length:
            faces = sh.polygonize(sh.get_parts(sh.node(line)))
            areas.append(faces.area)
    return math.hypot(*areas)


def _supplies(ctx, ref):
    for pad in ctx.pad_map[ref]:
        if pad.net in ctx.grounds | ctx.switch:
            continue
        pin = ctx.pin.get((ref, pad.pin))
        if not pin or pin.electrical_type == "power_out":
            continue
        label = ctx.function(pad)
        if label.startswith(("VBAT", "VREF", "VOUT")) or label in {"OUT", "VO", "EN", "CE"}:
            continue
        if (
            supply_pin(pin)
            or (label in {"PVIN", "AVIN", "VDD", "VCC"} and pad.net in ctx.rails)
            or (pad.net in ctx.rails and (not label or label.isdigit()))
        ):
            yield pad


def _capacitors(ctx, net, gnd):
    """Separate evidence of absence from absent metadata."""
    unknown = False
    candidates = []
    models = ctx.intent.models.get("capacitors", {})
    for part in ctx.attached[net]:
        if part.kind != "capacitor" or nets(part) != {net, gnd}:
            continue
        fields = capacitor_fields(part.placement) if part.placement else None
        model = models.get(part.ref, {}) if isinstance(models, dict) else {}
        value = model.get("nominal_f") if isinstance(model, dict) else None
        if not isinstance(value, (int, float)) or value <= 0:
            value = fields.nominal if fields else None
        if not value:
            unknown = True
            continue
        if not (1e-9 <= value <= 22.00001e-6) or re.search(
            "TANTAL|ELECTROLY|钽电容|电解", description(part)
        ):
            continue
        for a in ctx.pads_for(part.ref, net):
            for b in ctx.pads_for(part.ref, gnd):
                candidates.append((a, b))
    return candidates, unknown


def _best_loop(ctx, supply, ground, caps):
    def bound(pair):
        a, b = pair
        return math.dist(xy(supply), xy(a)) + math.dist(xy(b), xy(ground)) + math.dist(xy(a), xy(b))

    best = None
    for a, b in sorted(caps, key=bound):
        if best and bound((a, b)) > best[0]:
            break
        out = ctx.copper.route(supply, a)
        ret = ctx.copper.route(ground, b)
        if not out or not ret:
            continue
        total = out.length + ret.length + math.dist(out.points[-1], ret.points[-1])
        total += math.dist(out.points[0], ret.points[0])
        key = (total, pad_key(a), pad_key(b))
        if best is None or key < best[:3]:
            best = (*key, a, out, ret)
    if not best:
        return None
    total, _, _, a, out, ret = best
    points = (*out.points, *reversed(ret.points), out.points[0])
    area = loop_area(points)
    return dict(
        capacitor=a.refdes,
        ground_pin=ground.pin,
        ground_net=ground.net,
        power_mm=round(out.length, 6),
        return_mm=round(ret.length, 6),
        connection_mm=round(total - out.length - ret.length, 6),
        length_mm=round(total, 6),
        area_mm2=round(area, 6),
        layer_changes=out.hops + ret.hops,
        sparse=out.sparse or ret.sparse,
    )


def check_decoupling(ctx):
    """Use the nearest physical ground pin in the supply's return domain."""
    audit = ctx.audit
    by_net = {}
    for ref, part in ctx.parts.items():
        if part.kind not in ICS:
            continue
        for p in _supplies(ctx, ref):
            rail = ctx.intent.get_rail(p.net)
            domain = rail.return_gnd_net if rail else None
            grounds = ctx.grounds_for(ref, domain, terminals=True)
            if not grounds:
                audit.skipped["missing_ground_pin"] += 1
                continue
            # A converter bonded to the same GND with both PGND and AGND
            # uses its nearest physical return, not the first pad in the file.
            g = min(grounds, key=lambda q: (math.dist(xy(q), xy(p)), pad_key(q)))
            ctx.rails.add(p.net)
            key = p.net, g.net
            if key not in by_net:
                by_net[key] = _capacitors(ctx, *key)
            caps, unknown = by_net[key]
            if not caps and unknown:
                audit.skipped["unresolved_capacitance"] += 1
                continue
            audit.record(
                "LAY_DECOUPLING_MISSING",
                len({c.refdes for c, _ in caps}),
                pad=p,
                ground_pin=g.pin,
                ground_net=g.net,
            )
            if not caps:
                continue
            loop = _best_loop(ctx, p, g, caps)
            if not loop:
                if unknown or not all(
                    any(n == name for n, _ in ctx.copper.lines.keys() | ctx.copper.fills.keys())
                    for name in key
                ):
                    audit.skipped["unresolved_return_copper"] += 1
                    continue
                audit.record(
                    "LAY_DECOUPLING_OPEN",
                    0,
                    pad=p,
                    ground_pin=g.pin,
                    ground_net=g.net,
                    capacitors=sorted({c.refdes for c, _ in caps}),
                )
                continue
            if unknown and (
                LAYOUT_LIMITS["LAY_DECOUPLING_LENGTH"].tripped(loop["length_mm"])
                or LAYOUT_LIMITS["LAY_DECOUPLING_AREA"].tripped(loop["area_mm2"])
            ):
                # An unlabelled nearby capacitor could close a much shorter loop.
                # Do not advise moving an identified bulk part in its place.
                audit.skipped["unresolved_capacitance"] += 1
                continue
            audit.checked["LAY_DECOUPLING_OPEN"] += 1
            audit.loops.append(dict(refdes=ref, pin=p.pin, net=p.net, **loop))
            # One actionable finding per pair. Include both measurements even
            # when both limits trip; do not flood the board with duplicate fixes.
            if LAYOUT_LIMITS["LAY_DECOUPLING_LENGTH"].tripped(loop["length_mm"]):
                audit.record("LAY_DECOUPLING_LENGTH", loop["length_mm"], pad=p, **loop)
                audit.checked["LAY_DECOUPLING_AREA"] += 1
            else:
                audit.checked["LAY_DECOUPLING_LENGTH"] += 1
                audit.record("LAY_DECOUPLING_AREA", loop["area_mm2"], pad=p, **loop)


_CLAMP = re.compile(
    r"(?<![A-Z0-9])(?:TVS|ESD|USBLC|RCLAMP|PESD|TPD\d)|浪涌保护|静电防护|静电保护|瞬态抑制|"
    r"(?:EMI|EMC|FEED.?THROUGH)[\s_-]*FILTER|接口滤波|穿心电容"
)


def _is_shunt(ctx, part):
    if not ctx.grounds_for(part.ref):
        return False
    # A generic diode or an arbitrary capacitor on an interface is not proof
    # of protection. Do not treat steering diodes or the crystal load as TVS.
    return bool(_CLAMP.search(description(part))) and part.kind not in {
        "connector",
        "clock_source",
        "mcu_soc",
    }


def _channels(ctx, net):
    """Join endpoints through at most one verified inline filter channel.

    The opposite side must actually reach its endpoint. A collapse to the
    local land would get the stub right but give a false arrival order. Keep
    the remote trace and approximate the device itself by its land spacing.
    """
    for part in ctx.attached[net]:
        if _is_shunt(ctx, part):
            continue
        if part.kind == "connector" or part.kind in ICS:
            for pad in ctx.pads_for(part.ref, net):
                yield part, pad, pad, 0.0, False
            continue
        if part.kind not in {"cm_choke", "inductor_bead", "resistor"}:
            continue
        if part.kind == "resistor":
            ohms = resistor(part)
            if ohms is None or not 0 <= ohms <= 200:
                continue
        for pair in part.channels():
            if net not in pair:
                continue
            other = next(n for n in pair if n != net)
            if other in ctx.grounds | ctx.rails:
                continue
            near, far = ctx.pads_for(part.ref, net), ctx.pads_for(part.ref, other)
            if len(near) != 1 or len(far) != 1:
                ctx.audit.skipped["filter_channel_ambiguous"] += 1
                continue
            across = math.dist(xy(near[0]), xy(far[0]))
            for end in ctx.attached[other]:
                if end.kind not in ICS | {"connector"} or _is_shunt(ctx, end):
                    continue
                for pad in ctx.pads_for(end.ref, other):
                    path = ctx.copper.route(far[0], pad)
                    if not path:
                        ctx.audit.skipped["filter_unrouted"] += 1
                        continue
                    yield end, near[0], pad, across + path.length, path.sparse


def _return_to_connector(ctx, entry, chip, guard):
    lengths = []
    for target in ctx.grounds_for(entry.ref):

        def best(ref, target=target):
            ds = [
                r.length
                for p in ctx.grounds_for(ref, target.net, terminals=True)
                if (r := ctx.copper.route(target, p))
            ]
            return min(ds, default=None)

        a, b = best(guard.ref), best(chip.ref)
        if a is not None and b is not None:
            lengths.append((a, b, target.pin))
    # Both discharge paths must terminate at the same accessible reference.
    return min(lengths, default=None)


def check_protection(ctx):
    processed = set()
    for net, devices in sorted(ctx.attached.items()):
        if net in ctx.grounds | ctx.switch:
            continue
        guards = [part for part in devices if _is_shunt(ctx, part)]
        if not guards:
            continue
        pairs = list(_channels(ctx, net))
        for source, a, start, before, first_sparse in pairs:
            if source.kind != "connector":
                continue
            for chip, b, end, after, last_sparse in pairs:
                if chip.kind not in ICS or a == b:
                    continue
                direct = ctx.copper.route(a, b)
                if not direct:
                    ctx.audit.skipped["interface_unrouted"] += 1
                    continue
                candidates = []
                for guard in guards:
                    for tap in ctx.pads_for(guard.ref, net):
                        left, right = ctx.copper.route(a, tap), ctx.copper.route(b, tap)
                        if not left or not right:
                            continue
                        # For a routed tree this is exactly the T leg; with
                        # parallel paths it is half the detour via the clamp.
                        excess = max(0, (left.length + right.length - direct.length) / 2)
                        candidates.append(
                            (
                                excess,
                                left.length + before,
                                pad_key(tap),
                                guard,
                                tap,
                                right.length + after,
                                left.sparse or right.sparse,
                            )
                        )
                if not candidates:
                    ctx.audit.skipped["protection_unrouted"] += 1
                    continue
                stub, distance, _, guard, tap, right, sparse = min(candidates, key=lambda c: c[:3])
                chip_distance = before + direct.length + after
                key = (source.ref, chip.ref, net, guard.ref)
                if key in processed:
                    continue
                processed.add(key)
                details = dict(
                    connector=source.ref,
                    protected=chip.ref,
                    chip_pin=end.pin,
                    connector_pin=start.pin,
                    inline_mm=round(before + after, 6),
                    sparse=sparse or first_sparse or last_sparse or direct.sparse,
                    entry_mm=round(distance, 6),
                    chip_mm=round(chip_distance, 6),
                    stub_mm=round(stub, 6),
                    tap_to_chip_mm=round(right, 6),
                    branch_mm=round(max(0, distance - stub), 6),
                )
                # A long branch in front of the chip is still a stub, but its
                # actual takeoff isn't after the IC. Keep the wording literal.
                if LAYOUT_LIMITS["LAY_PROTECTION_ORDER"].tripped(distance - chip_distance):
                    ctx.audit.record(
                        "LAY_PROTECTION_ORDER", distance - chip_distance, pad=tap, **details
                    )
                else:
                    ctx.audit.record("LAY_PROTECTION_STUB", stub, pad=tap, **details)
                ret = _return_to_connector(ctx, source, chip, guard)
                if ret:
                    via_guard, via_chip, gnd_pin = ret
                    ctx.audit.record(
                        "LAY_PROTECTION_RETURN",
                        via_guard - via_chip,
                        pad=tap,
                        ground_pin=gnd_pin,
                        guard_return_mm=round(via_guard, 6),
                        chip_return_mm=round(via_chip, 6),
                        **details,
                    )
                else:
                    ctx.audit.skipped["protection_ground_unresolved"] += 1
