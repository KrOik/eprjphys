"""Bind repeatable connection patterns to fitted physical pads. No board writes."""

from __future__ import annotations

from collections import defaultdict
from itertools import pairwise

from eprjphys.core.net_classification import is_cross_pair, is_unassigned_net_name

from . import functional_loops, route_quality, sense_pair
from .layout_model import ICS, LayoutContext
from .pad_probes import MAX_PAIRS, PadIndex, fields, items, label, number

_PARTS = {
    "bypass": {"capacitor"},
    "series": {"resistor", "inductor_bead"},
    "sense-filter": {"resistor"},
    "kelvin": {"resistor"},
    "crystal": {"clock_source"},
    "usb2": {"connector"},
}
_LOCAL = {"link", "bypass", "series"}
_PAIRS = {"usb2", "differential"}
_USB = ("A6", "A7", "B6", "B7")
_CHECKS = {
    "link": "Check endpoint roles, width, return and clearance.",
    "bypass": "Confirm the supply group, return pin, local loop and capacitor land escapes.",
    "series": "Confirm source and load direction. Check both nets for branches and backtracking.",
    "kelvin": "Verify the pickup at each shunt land and separate sense copper from load current.",
    "crystal": "Check the crystal pinout, load network, oscillator guidance and reference plane.",
    "usb2": "Check both plug orientations, branch joins, stubs, coupling and reference continuity.",
    "differential": "Check polarity, paired transitions, stubs, skew, impedance and fanout.",
    "power-loop": "Verify switching state, current, return, copper necks and via capacity.",
    "power-path": "Check each segment. External contacts do not imply circuit closure.",
    "sense-filter": "Check pickup location, bias, input return and the sense resistor function.",
    "label-row": "Check each pin against its legend, net and orientation on the assembled board.",
}


def _by_net(pads, net):
    return sorted((p for p in pads if p.net == net), key=label)


def _fitted(index, ctx, name, *, free_land=False):
    pad = index.pad(name)
    # A free battery or test pad has no footprint. It can terminate a path,
    # but two objects named PAD never imply a component or internal transfer.
    if (
        free_land
        and pad.refdes not in index.parts
        and pad.is_conductive
        and not is_unassigned_net_name(pad.net)
    ):
        return pad
    part = index.part(pad.refdes)
    if (
        part.dnp
        or part.refdes not in ctx.parts
        or not pad.is_conductive
        or is_unassigned_net_name(pad.net)
    ):
        raise ValueError(f"Expected an assigned, fitted physical endpoint: {name!r}.")
    return pad


def discover_patterns(board, *, limit=30):
    """List candidates. Never resolve electrical ambiguity by proximity or record order."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be in [1, 200]")
    ctx = LayoutContext(board)
    idx = PadIndex(board)
    matches = []
    by_net = defaultdict(list)
    for pad in ctx.pads:
        if pad.refdes in ctx.parts and not is_unassigned_net_name(pad.net):
            by_net[pad.net].append(pad)
    for ref, part in sorted(ctx.parts.items()):
        pads = ctx.pads_for(ref)
        names = {p.pin: p.net for p in pads}
        if part.kind == "connector" and all(k in names for k in _USB):
            if names["A6"] != names["B6"] or names["A7"] != names["B7"]:
                matches.append(
                    dict(part=ref, kind="usb2", reason="contacts_require_segment_review")
                )
                continue
            kind, nets = "usb2", [names["A6"], names["A7"]]
        elif part.kind == "clock_source":
            kind = "crystal"
            nets = sorted({p.net for p in pads if p.net not in ctx.grounds | ctx.rails})
        elif len(pads) == 2 and part.kind == "capacitor":
            hi = [p.net for p in pads if p.net in ctx.rails]
            lo = [p.net for p in pads if p.net in ctx.grounds]
            if len(hi) != 1 or len(lo) != 1:
                continue
            kind, nets = "bypass", hi + lo
        elif len(pads) == 2 and part.kind in _PARTS["series"]:
            nets = sorted(p.net for p in pads)
            if any(n in ctx.grounds | ctx.rails for n in nets):
                continue
            kind = "series"
        else:
            continue
        if len(set(nets)) != 2 or any(is_unassigned_net_name(n) for n in nets):
            continue
        if kind == "series" and is_cross_pair(*nets, idx.paired_nets):
            # A resistor across a bus is not two successive signal legs.
            # Preserve the net/land mapping without guessing polarity or purpose.
            matches.append(
                dict(
                    kind="differential",
                    part=ref,
                    nets=nets,
                    lands=[label(_by_net(pads, net)[0]) for net in nets],
                    reason="check_cross_pair_termination",
                )
            )
            continue
        ends = [[p for p in by_net[net] if p.refdes != ref] for net in nets]
        if kind != "series":
            targets = set.intersection(*({p.refdes for p in group} for group in ends))
            targets = {r for r in targets if ctx.parts[r].kind in ICS}
            ends = [[p for p in group if p.refdes in targets] for group in ends]
        if not all(ends):
            continue
        row = dict(kind=kind, part=ref, nets=nets)
        choices = [sorted(label(p) for p in group) for group in ends]
        if all(len(group) == 1 for group in choices):
            recipe = dict(kind=kind, part=ref, pins=[a[0] for a in choices])
            try:
                _bind(idx, ctx, recipe)
            except ValueError as exc:
                row["reason"] = str(exc)
            else:
                row["recipe"] = recipe
        else:
            row.update(
                reason="select_pins",
                choices=[a[:16] for a in choices],
                choice_counts=list(map(len, choices)),
            )
        matches.append(row)
    return dict(
        mode="discover",
        matches=matches[:limit],
        omitted_count=max(len(matches) - limit, 0),
        scope="Topology hints. Confirm roles. Supply explicit pins for other patterns.",
    )


def _bind(index, ctx, recipe):
    kind = recipe.get("kind") if isinstance(recipe, dict) else None
    if not isinstance(kind, str) or kind not in _CHECKS:
        raise ValueError(f"Select a pattern kind from {sorted(_CHECKS)}.")
    required = {"kind", "pins"}
    if kind in _PARTS:
        required.add("part")
    optional = ("reference", "through") if kind in _PAIRS else ()
    if kind == "usb2":
        optional += ("contacts",)
    if kind in _LOCAL:
        optional += ("width_mm", "clearance_mm")
    fields(recipe, "recipe", required, optional)
    ids = items(recipe["pins"], "pins", 32)
    pads = [
        _fitted(
            index,
            ctx,
            key,
            free_land=(
                kind in {"link", "series", "sense-filter", "power-path"} and i in (0, len(ids) - 1)
            ),
        )
        for i, key in enumerate(ids)
    ]
    if len(set(ids)) != len(ids):
        raise ValueError("Expected distinct endpoints.")
    if kind == "power-path":
        if len(ids) < 4 or len(ids) % 2:
            raise ValueError("Expected pairs along the open power path.")
        links = list(zip(pads[::2], pads[1::2], strict=True))
        if any(a.net != b.net or a.refdes == b.refdes for a, b in links) or any(
            b.refdes != c.refdes or b.net == c.net
            for (_, b), (c, _) in zip(links, links[1:], strict=False)
        ):
            raise ValueError("Each leg must share a net and continue through one fitted part.")
        return [("path", links)]
    if kind == "power-loop":
        if len(ids) < 4 or len(ids) % 2 or any("," in key for key in ids):
            raise ValueError("Expected complete outgoing and return pad pairs.")
        # A closed sequence through the named parts, not a set of disconnected nets.
        _, links = next(functional_loops._explicit(ctx, [",".join(ids)]))
        return [("loop", links)]
    if kind == "differential":
        if len(pads) != 4:
            raise ValueError(
                "Expected positive source, positive load, negative source, negative load."
            )
        a, b, c, d = pads
        if (
            a.net != b.net
            or c.net != d.net
            or a.net == c.net
            or a.refdes != c.refdes
            or b.refdes != d.refdes
            or a.refdes == b.refdes
        ):
            raise ValueError("Pair each distinct net across the same source and load.")
        return [("pair", [(a, b), (c, d)])]
    if len(pads) != 2:
        raise ValueError("Expected two pins.")
    a, b = pads
    if kind == "link":
        # A regulator tab or a duplicate power pin may need an explicit
        # external tie. Measure PCB copper only, never infer an internal short.
        if a.net != b.net:
            raise ValueError("Expected two distinct physical pads on the same net.")
        return [("link", [(a, b)])]
    ref = index.part(recipe["part"]).refdes
    if ref not in ctx.parts or ctx.parts[ref].kind not in _PARTS[kind]:
        raise ValueError(f"Expected a fitted {kind} component ({sorted(_PARTS[kind])}).")
    if a.net == b.net or ref in {a.refdes, b.refdes}:
        raise ValueError("Use two distinct nets at endpoints outside the selected component.")
    if kind not in ("series", "sense-filter") and a.refdes != b.refdes:
        raise ValueError(f"{kind} requires two pins on the same device.")
    if kind == "usb2":
        contacts = items(recipe.get("contacts", [f"{ref}.{pin}" for pin in _USB]), "contacts", 4)
        physical = [_fitted(index, ctx, k) for k in contacts]
        if (
            len(set(contacts)) != 4
            or [p.refdes for p in physical] != [ref] * 4
            or [p.net for p in physical] != [a.net, b.net] * 2
        ):
            raise ValueError("Map four distinct A+, A-, B+, B- contacts to the two receiver nets.")
        return [
            ("A", [(physical[0], a), (physical[1], b)]),
            ("B", [(physical[2], a), (physical[3], b)]),
        ]
    if kind != "crystal" and len(index.by_ref[ref]) != 2:
        raise ValueError(f"{ref} must have two physical lands.")
    x, y = (_by_net(index.by_ref[ref], p.net) for p in pads)
    if len(x) != 1 or len(y) != 1:
        raise ValueError(f"Expected one land on {ref} for each named net.")
    left, right = (_fitted(index, ctx, label(p)) for p in (x[0], y[0]))
    if kind == "bypass" and (a.net in ctx.grounds or b.net not in ctx.grounds):
        raise ValueError(
            "Supply pin first, matching ground second. Use power-loop for floating supplies."
        )
    if kind == "series" and ({a.net, b.net} & ctx.grounds):
        raise ValueError("Check for a shunt or pull. Use sense-filter for verified sense inputs.")
    if kind == "series" and is_cross_pair(a.net, b.net, index.paired_nets):
        raise ValueError("Check cross-pair termination. Use differential with through contacts.")
    return [(kind, [(a, left), (right, b)])]


def _contact_pairs(index, ctx, recipe, cases):
    """Only bind unambiguous inline contacts on the same two nets, in physical order."""
    if "through" not in recipe:
        return []
    ids = items(recipe["through"], "through", 16)
    if not ids or len(ids) % 2:
        raise ValueError("Expected one to eight ordered positive/negative contact pairs.")
    pads = [_fitted(index, ctx, name) for name in ids]
    nets = [a.net for a, _ in cases[0][1]]
    ends = {p.refdes for _, links in cases for link in links for p in link}
    if len(set(ids)) != len(ids) or any(p.refdes in ends for p in pads):
        raise ValueError("Use distinct inline contacts outside the two endpoint devices.")
    for p, n in zip(pads[::2], pads[1::2], strict=True):
        if p.refdes != n.refdes or [p.net, n.net] != nets:
            raise ValueError(
                "Each through pair must share a device and preserve both net names and polarity."
            )
    return list(zip(ids[::2], ids[1::2], strict=True))


def _check_contact_order(nets, through, trunks):
    legs = []
    for net, pads in zip(nets, zip(*through, strict=True), strict=True):
        trunk = next((t for t in trunks if t["net"] == net), {})
        by_pad = {b["pad"]: b for b in trunk.get("branches", [])}
        spans = [by_pad.get(p, {}).get("main_intervals_mm", []) for p in pads]
        if trunk.get("length_mm") is None or any(
            by_pad.get(p, {}).get("stub_mm") is None for p in pads
        ):
            status = "unchecked"
        elif any(not s for s in spans):
            status = "off_trunk"
        elif any(len(s) != 1 for s in spans):
            status = "multiple_contacts"
        elif any(a[0][1] >= b[0][0] for a, b in pairwise(spans)):
            status = "order_conflict"
        else:
            status = "in_order"
        legs.append(dict(net=net, pads=list(pads), status=status, intervals_mm=spans))
    return dict(
        legs=legs,
        verified=all(r["status"] == "in_order" for r in legs),
        scope="Ordered inline lands only. Check the other branches independently.",
    )


def _pair_tools(ctx, case, terminals, nets, trunks, through):
    """Return plugin requests without exports or writes, including dynamic MCP entry points."""
    handoff = {"scope": "Bind board_path or board_ref. Confirm the rules and endpoints first."}
    stops = [tuple(a for a, _ in terminals), *through, tuple(b for _, b in terminals)]
    if any("," in endpoint for stop in stops for endpoint in stop):
        return dict(handoff, reason="unrepresentable_endpoint")
    spans = [
        {
            "span_id": f"pair_{case}_{i}" if through else f"pair_{case}",
            "role": "trunk",
            "pair": "/".join(nets),
            "nets": nets,
            "start_endpoint": ",".join(start),
            "end_endpoint": ",".join(end),
            "constraints": {"tune_allowed": False},
        }
        for i, (start, end) in enumerate(pairwise(stops), 1)
    ]
    handoff["route"] = dict(
        tool="eprjphys_patch_plan_route",
        call_via="eprjphys_kit_write",
        arguments={"spans": spans, "style": "arc"},
    )
    if len(trunks) != 2 or any(t["status"] == "unchecked" for t in trunks):
        return dict(handoff, reason="verify_both_trunks_before_matching")
    if (
        case in ("A", "B")
        or any(
            {label(p) for p in ctx.pads if p.net == net} != set(ports)
            for net, ports in zip(nets, terminals, strict=True)
        )
        or any(row["max_stub_mm"] for row in trunks)
    ):
        return dict(handoff, reason="resolve_branches_before_matching")
    handoff["length_match"] = dict(
        tool="eprjphys_patch_plan_length_match",
        call_via="eprjphys_kit_read",
        arguments=dict(
            nets=nets, mode="intra_pair_bump", style="arc", spacing_ratio=3.5, max_edits_per_net=1
        ),
    )
    return handoff


def _measure(ctx, recipe, case, links, through):
    kind = recipe["kind"]
    args = []
    nets = [a.net for a, _ in links]
    terminals = [(label(a), label(b)) for a, b in links]
    result = dict(case=case, links=terminals, nets=nets, audit_args=args)
    if kind in {"bypass", "power-loop"}:
        key = ",".join(k for pair in terminals for k in pair)
        args.extend(["--functional-loop", key])
        result["loop"] = functional_loops.evaluate(
            ctx,
            {},
            loops=[key],
            include_inferred=False,
        )["loops"][0]
    elif kind in _PAIRS:
        if set(nets) & (ctx.grounds | ctx.rails):
            raise ValueError("Expected distinct data nets, not supply or ground.")
        args.extend(["--signal-pair", *nets])
        for a, b in terminals:
            args.extend(["--trunk", a, b])
        returns = []
        if "reference" in recipe:
            ref = recipe["reference"]
            if not isinstance(ref, str) or ref not in ctx.copper.nets or ref in nets:
                raise ValueError("Choose a distinct, present return reference.")
            for net in nets:
                args.extend(["--return-path", net, ref])
                returns.append((net, ref))
        metrics = route_quality.evaluate(
            ctx,
            pairs=[nets],
            trunks=terminals,
            returns=returns,
            through_pads={pad for step in through for pad in step},
        )
        result.update(
            trunks=[row for row in metrics["trunks"] if row["net"] in nets],
            pair=next(row for row in metrics["pairs"] if list(row["nets"]) == nets),
            returns=[
                r
                for r in metrics["returns"]
                if (r["signals"][0], r["reference"]) in returns and not r["driver"]
            ],
        )
        if through:
            result["through"] = _check_contact_order(nets, through, result["trunks"])
        result["planner"] = _pair_tools(ctx, case, terminals, nets, result["trunks"], through)
    else:
        # A shunt is not a power conductor between its sense pins. Keep each net separate.
        legs = []
        for a, b in links:
            if nets.count(a.net) == 1:
                args.extend(["--trunk", label(a), label(b)])
            route = ctx.copper.route_exact(a, b)
            legs.append(
                dict(
                    net=a.net,
                    route_mm=round(route.length, 6) if route else None,
                    hops=route.hops if route else None,
                )
            )
        result["legs"] = legs
        if kind == "kelvin":
            from .layout_audit import _centerline

            positive, negative = links
            result["pickup"] = sense_pair.measure_pickup(
                ctx, _centerline, recipe["part"], [positive], [negative[::-1]]
            )
            result["pickup"]["source"] = "explicit_pins"
            result["pickup"]["independent_pickup_verified"] = False
            if not sense_pair._is_sensor(ctx.parts[recipe["part"]]):
                result["pickup"]["issues"].append("confirm_shunt_function")
                if result["pickup"]["status"] == "pass":
                    result["pickup"]["status"] = "review"
    return result


def _measurements(case):
    """Use only measured paths. Missing copper is never a zero length improvement."""
    if "pair" in case:
        pair = case["pair"]
        trunks = case["trunks"]
        legs = pair.get("legs", [])
        covered = len(trunks) == len(legs) == 2 and all(t["status"] != "unchecked" for t in trunks)
        metrics = dict.fromkeys(
            (
                "skew_mm",
                "longest_stub_mm",
                "longest_uncoupled_mm",
                "minimum_coupled_fraction",
                "max_vias",
            )
        )
        if covered:
            metrics.update(
                skew_mm=pair["skew_mm"],
                longest_stub_mm=max(t["max_stub_mm"] for t in trunks),
                longest_uncoupled_mm=max(leg["longest_uncoupled_mm"] for leg in legs),
                minimum_coupled_fraction=round(
                    min(leg["coupled_mm"] / leg["trace_mm"] for leg in legs), 6
                ),
                max_vias=max(t["via_count"] for t in trunks),
            )
        if "through" in case:
            states = [leg["status"] for leg in case["through"]["legs"]]
            metrics["through_legs_failed"] = (
                None if "unchecked" in states else sum(s != "in_order" for s in states)
            )
        if case["returns"]:
            gaps = [row.get("max_gap_mm") for row in case["returns"]]
            metrics["max_reference_gap_mm"] = (
                max(gaps) if len(gaps) == 2 and None not in gaps else None
            )
        return metrics
    if "loop" in case:
        loop = case["loop"]
        return {key: loop[key] for key in ("total_copper_mm", "projected_area_mm2")}
    metrics = {
        f"{i}/{leg['net']}/{key}": leg[key]
        for i, leg in enumerate(case["legs"])
        for key in ("route_mm", "hops")
    }
    if "pickup" in case:
        metrics.update(
            skew_mm=case["pickup"]["skew_mm"],
            projected_loop_mm2=case["pickup"]["projected_loop_mm2"],
        )
    return metrics


def compare_patterns(before, after):
    """Report losses per orientation. An improved worst skew cannot erase a new long stub."""
    if before.get("mode") == after.get("mode") == "batch":
        comparisons = [
            compare_patterns(a, b) for a, b in zip(before["results"], after["results"], strict=True)
        ]
        return dict(
            actions=[r["action"] for r in comparisons],
            results=comparisons,
            scope="Ordered per-recipe comparisons. No automatic aggregate verdict.",
        )

    def binding(report):
        return report["kind"], [
            (
                case["case"],
                case["links"],
                case["nets"],
                case["audit_args"],
                case.get("axis"),
                case.get("layer"),
                case.get("bounds_mm"),
                [leg["pads"] for leg in case.get("through", {}).get("legs", [])],
            )
            for case in report["cases"]
        ]

    if binding(before) != binding(after):
        raise ValueError("Pattern endpoints or return references changed.")
    changes = []
    for a, b in zip(before["cases"], after["cases"], strict=True):
        for key, old in a["metrics"].items():
            new = b["metrics"][key]
            if new is None or old is None:
                state = "unknown" if new is old else "lost" if new is None else "newly_measured"
            elif abs(new - old) <= 1e-6:
                state = "unchanged"
            else:
                better = new > old if key == "minimum_coupled_fraction" else new < old
                state = "improved" if better else "worse"
            changes.append(dict(case=a["case"], metric=key, before=old, current=new, change=state))
    states = {c["change"] for c in changes}
    decision = (
        "lost_coverage"
        if "lost" in states
        else "incomplete"
        if "unknown" in states
        else "tradeoff"
        if "worse" in states and "improved" in states
        else "review_regression"
        if "worse" in states
        else "remeasure"
        if "newly_measured" in states
        else "verify_physics"
        if "improved" in states
        else "unchanged"
    )
    return dict(
        action=decision,
        changes=changes,
        scope="Per-case geometry only. Check budgets, physical gates and native DRC separately.",
    )


def bind_pattern(board, recipe):
    """Match a saved recipe. The binding and all measurements use the same board."""
    index = PadIndex(board)
    ctx = LayoutContext(board)
    if isinstance(recipe, dict) and recipe.get("kind") == "channels":
        return _channels(index, ctx, recipe)
    if not isinstance(recipe, list):
        return _bind_and_measure(index, ctx, recipe)
    if not items(recipe, "recipes", MAX_PAIRS):
        raise ValueError("Empty recipe list.")
    results = []
    for i, item in enumerate(recipe):
        try:
            results.append(_bind_and_measure(index, ctx, item))
        except ValueError as exc:
            raise ValueError(f"recipes[{i}]: {exc}") from exc
    return dict(
        mode="batch",
        count=len(results),
        results=results,
        scope="Same saved board, in recipe order. Independent previews cannot be merged safely.",
    )


def _group_pair_request(results):
    """Join only disjoint, single-orientation constraints before routing. Never join plans."""
    spans, seen = [], set()
    for i, row in enumerate(results):
        case = row["cases"][0]
        route = case["planner"].get("route")
        if not route or seen.intersection(case["nets"]):
            return {"reason": "check_endpoints_and_shared_nets_individually"}
        seen.update(case["nets"])
        spans.extend(
            dict(span, span_id=f"channel_{i}_{j}")
            for j, span in enumerate(route["arguments"]["spans"])
        )
        if len(spans) > 8:
            return {"reason": "select_a_smaller_group_of_at_most_eight_spans"}
    return {
        "route": dict(route, arguments=dict(route["arguments"], spans=spans)),
        "scope": "One paired route planning request. Bind the board and verify each endpoint.",
    }


def _channels(index, ctx, recipe):
    from .pattern_channels import expand_channels

    results = []
    for group, item, spec in expand_channels(index, recipe):
        try:
            result = _bind_and_measure(index, ctx, spec)
        except ValueError as exc:
            raise ValueError(f"groups[{group}] template[{item}]: {exc}") from exc
        results.append(dict(group=group, template_index=item, recipe=spec, **result))
    report = dict(
        mode="batch",
        kind="channels",
        groups=len(recipe["groups"]),
        count=len(results),
        results=results,
        scope="Same saved board. Verify channel roles and polarity from the schematic.",
    )
    if len(results) > 1 and all(r["kind"] == "differential" for r in results):
        report["planner"] = _group_pair_request(results)
    if "width_mm" in recipe:
        from .pattern_routes import plan_group_links

        if any(r["kind"] not in _LOCAL for r in results):
            raise ValueError("Joint preview supports only bypass, series and link.")
        gap = recipe.get("clearance_mm")
        report["preview"] = plan_group_links(
            ctx.board,
            [r["cases"][0]["links"] for r in results],
            width_mm=number(recipe["width_mm"], "width_mm", 0.0001, 100),
            clearance_mm=(
                number(gap, "clearance_mm", 0, 100) if "clearance_mm" in recipe else None
            ),
        )
    return report


def _bind_and_measure(index, ctx, recipe):
    if isinstance(recipe, dict) and recipe.get("kind") == "label-row":
        from .label_row import check_label_row

        case = check_label_row(index, ctx, recipe)
        return dict(
            mode="bind",
            kind="label-row",
            cases=[case],
            check=_CHECKS["label-row"],
            scope="Read-only legend registration. Inspect face, polarity and content manually.",
        )
    cases = _bind(index, ctx, recipe)
    kind = recipe["kind"]
    through = _contact_pairs(index, ctx, recipe, cases)
    results = [_measure(ctx, recipe, case, links, through) for case, links in cases]
    for case in results:
        case["metrics"] = _measurements(case)
    response = dict(
        mode="bind",
        kind=kind,
        cases=results,
        check=_CHECKS[kind],
        scope="Read-only measurement. Run layout-audit and native checks before signoff.",
    )
    if kind in _PAIRS:
        skews = [row["pair"].get("skew_mm") for row in results]
        valid = all(n is not None for n in skews) and all(
            len(row["trunks"]) == 2 and all(t["status"] != "unchecked" for t in row["trunks"])
            for row in results
        )
        response.update(all_trunks_measured=valid, worst_skew_mm=max(skews) if valid else None)
    if kind in ("bypass", "series", "sense-filter"):
        ref = recipe["part"]
        response["placement_pairs"] = [
            dict(from_pad=label(x), to_pad=label(y))
            if x.refdes == ref
            else dict(from_pad=label(y), to_pad=label(x))
            for x, y in cases[0][1]
        ]
    if "clearance_mm" in recipe and "width_mm" not in recipe:
        raise ValueError("clearance_mm requires width_mm.")
    if "width_mm" in recipe:
        from .pattern_routes import plan_local_links

        width = number(recipe["width_mm"], "width_mm", 0.0001, 100)
        gap = (
            None
            if "clearance_mm" not in recipe
            else number(recipe["clearance_mm"], "clearance_mm", 0, 100)
        )
        response["preview"] = plan_local_links(
            ctx.board,
            results[0]["links"],
            width_mm=width,
            clearance_mm=gap,
        )
    return response
