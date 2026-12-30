"""Resolve a through-hole endpoint against real, named copper layers."""

from __future__ import annotations

import math

import shapely as sh

from eprjphys.core.pcb_geometry import canonical_layer, pad_copper_polygon, pad_drill_polygon


def _multi(name):
    return canonical_layer(name) in {"Multi-Layer", "*", "*.Cu"}


def _through(pad):
    return bool(pad.drill_mm or pad.drill_outline_mm or _multi(pad.layer))


def _pad_layers(pad, layers, *, board=None):
    if not pad.is_conductive or any(cp.net and cp.net != pad.net for cp in pad.copper_polygons):
        return set()
    if not _through(pad):
        return {layers.get(canonical_layer(pad.layer, board=board))} - {None}
    if pad.plated is not True or not math.isfinite(pad.drill_mm) or pad.drill_mm <= 0:
        return set()
    hole = sh.Polygon(pad.drill_outline_mm) if pad.drill_outline_mm else pad_drill_polygon(pad)
    if hole is None or not hole.is_valid or not hole.contains(sh.Point(pad.x_mm, pad.y_mm)):
        return set()
    # A named contour is authoritative for its layer. A wildcard land applies
    # across the stack, never to a fictitious "Multi-Layer" routing plane.
    lands = [
        (cp.layer or pad.layer, sh.Polygon(cp.exterior_mm, cp.holes_mm))
        for cp in pad.copper_polygons
    ] or [(pad.layer, pad_copper_polygon(pad))]
    result = set()
    for name, land in lands:
        if land is None or not land.is_valid or land.is_empty:
            return set()
        # Accept either an uncut pad or an annulus with an explicit drill void.
        if not sh.contains_properly(land.union(hole), hole):
            return set()
        if _multi(name):
            result.update(layers.values())
        elif (canon := canonical_layer(name, board=board)) in layers:
            result.add(layers[canon])
        else:
            return set()
    if not _multi(pad.layer):
        result.intersection_update([layers.get(canonical_layer(pad.layer, board=board))])
    return result


def span_layer(board, start, end, nodes, default):
    """An unconstrained plated terminal takes the adjacent leg's layer, in either direction."""
    through = any(_through(p) for ep in (start, end) for p in ep.pads)
    if any(_multi(n.layer) or _multi(n.via_to_layer) for n in nodes) or any(
        ep.anchor and _multi(ep.layer) for ep in (start, end)
    ):
        return default, "Select a concrete routing layer for every anchor."
    initial = nodes[0].layer if nodes else start.layer or end.layer or default
    current = initial
    for node in nodes:
        if node.layer != current:
            return initial, f"Anchor {node.node_id} is on {node.layer}, expected {current}."
        if node.kind == "via_pair" and node.via_to_layer:
            current = node.via_to_layer
    if not through:
        if start.layer and start.layer != initial or end.layer and end.layer != current:
            return (
                initial,
                f"Need via_pair from {start.layer or current} to {end.layer or initial}.",
            )
        return initial, None

    copper = board.copper_layers()
    layers = {canonical_layer(s.name, board=board): s.name for s in copper}
    if len(layers) != len(copper) or not layers or any(not s or _multi(s) for s in layers):
        return default, "Missing or ambiguous physical copper layers."
    ends = []
    for ep in (start, end):
        allowed = set(layers.values())
        if ep.anchor:
            allowed.intersection_update([ep.layer])
        for p in ep.pads:
            try:
                allowed &= _pad_layers(p, layers, board=board)
            except (ValueError, sh.errors.GEOSException):
                allowed.clear()
            if not allowed:
                return default, f"No verified copper landing for {p.refdes}.{p.pin}."
        ends.append(allowed)
    if nodes:
        if (
            initial in ends[0]
            and current in ends[1]
            and all(
                n.layer in layers.values()
                and (not n.via_to_layer or n.via_to_layer in layers.values())
                for n in nodes
            )
        ):
            return initial, None
        return default, "Anchor layer does not match the plated landing."
    common = ends[0] & ends[1]
    if len(common) != 1:
        return default, "No unique common copper layer. Specify a routing anchor or via_pair."
    return common.pop(), None
