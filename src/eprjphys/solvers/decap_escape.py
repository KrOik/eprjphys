"""Per-pad decoupling capacitor escape length to effective layer-transition vias."""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from itertools import pairwise

import shapely as sh

from eprjphys.solvers import route_quality
from eprjphys.solvers.stitch_coverage import pad_shape

_EPS = 1e-6


def _pad_id(pad) -> str:
    return f"{pad.refdes}.{pad.pin}"


def _point(layer: str, xy: tuple[float, float]):
    return (layer, round(xy[0], 6), round(xy[1], 6))


def _discover_capacitors(ctx, functional):
    """Find decoupling capacitors from functional loops and multilayer rail-ground pairs."""
    caps: dict[str, dict] = {}

    def ensure(ref: str):
        if ref not in caps:
            caps[ref] = {"return_nets": set()}
        return caps[ref]

    if functional:
        for loop in functional.get("loops", ()):
            if loop.get("kind") not in {"bypass", "floating_supply"}:
                continue
            legs = loop.get("legs", ())
            ret_net = legs[-1]["net"] if legs else ""
            seen_refs = set()
            for leg in legs:
                for tok in (leg.get("start", ""), leg.get("end", "")):
                    ref = tok.partition(".")[0]
                    if ref:
                        seen_refs.add(ref)
            for ref in sorted(seen_refs):
                part = ctx.parts.get(ref)
                if not part or part.kind != "capacitor":
                    continue
                pads = ctx.pads_for(ref)
                if len(pads) == 2 and pads[0].net != pads[1].net:
                    entry = ensure(ref)
                    if ret_net:
                        entry["return_nets"].add(ret_net)

    if len(ctx.copper.layers) > 2:
        for ref, part in sorted(ctx.parts.items()):
            if part.kind != "capacitor":
                continue
            pads = ctx.pads_for(ref)
            if len(pads) != 2 or pads[0].net == pads[1].net:
                continue
            net_pair = {pads[0].net, pads[1].net}
            if (net_pair & ctx.grounds) and (net_pair & ctx.rails):
                ensure(ref)

    return caps


class _NetEscapeIndex:
    """Lazy per-net topology index for effective vias, traces, pads and planes."""

    def __init__(self, ctx, net: str):
        self.ctx = ctx
        self.net = net
        self.layers = ctx.copper.layers
        self.layer_idx = {name: i for i, name in enumerate(self.layers)}
        self.graph, self.pads = route_quality._tree(ctx, net)
        self._trace_geoms: dict[str, list[tuple[sh.LineString, float]]] = defaultdict(list)
        for t in ctx.board.traces:
            if (
                t.net == net
                and t.width_mm > 0
                and t.layer in self.layer_idx
                and t.start_mm != t.end_mm
            ):
                line = sh.LineString([t.start_mm, t.end_mm])
                self._trace_geoms[t.layer].append((line, t.width_mm))
        self._pad_geoms: dict[str, list[tuple[object, sh.Geometry]]] = defaultdict(list)
        for p in self.pads:
            levels = self.layers if (p.plated and p.drill_mm > 0) else [p.layer]
            geom = pad_shape(p)
            for lyr in levels:
                if lyr in self.layer_idx:
                    self._pad_geoms[lyr].append((p, geom))
        self._effective_vias: dict[
            str, list[tuple[object, tuple[str, ...], sh.Point, sh.Geometry]]
        ] = {}

    def _has_copper_on(
        self,
        layer: str,
        pt: sh.Point,
        disc: sh.Geometry,
        radius: float,
        *,
        exclude_pad=None,
    ) -> bool:
        plane = self.ctx.copper.plane(self.net, layer)
        if not plane.is_empty and plane.distance(pt) <= radius + _EPS:
            return True
        for line, width in self._trace_geoms.get(layer, ()):
            if line.distance(pt) <= radius + width / 2 + _EPS:
                return True
        for op, geom in self._pad_geoms.get(layer, ()):
            if op is exclude_pad:
                continue
            if geom.intersects(disc):
                return True
        return False

    def effective_vias(self, layer: str):
        if layer in self._effective_vias:
            return self._effective_vias[layer]
        rows = []
        for v in self.ctx.board.vias:
            if (
                v.net != self.net
                or v.is_tht_pad
                or v.drill_mm <= 0
                or v.plating_m <= 0
                or v.pad_mm < v.drill_mm
                or v.start_layer not in self.layer_idx
                or v.end_layer not in self.layer_idx
            ):
                continue
            lo, hi = sorted((self.layer_idx[v.start_layer], self.layer_idx[v.end_layer]))
            span = self.layers[lo : hi + 1]
            if layer not in span:
                continue
            pt = sh.Point(v.x_mm, v.y_mm)
            radius = v.pad_mm / 2
            disc = pt.buffer(radius, quad_segs=64)
            landings = tuple(
                other
                for other in span
                if other != layer and self._has_copper_on(other, pt, disc, radius)
            )
            if landings:
                rows.append((v, landings, pt, disc))
        self._effective_vias[layer] = rows
        return rows

    def non_cap_target_nodes(self, layer: str) -> set:
        nodes = set()
        layer_nodes = [n for n in self.graph if n[0] == layer]
        for op, geom in self._pad_geoms.get(layer, ()):
            part = self.ctx.parts.get(op.refdes)
            if part and part.kind == "capacitor":
                continue
            nodes.add(_point(layer, (op.x_mm, op.y_mm)))
            expanded = geom.buffer(_EPS)
            for n in layer_nodes:
                if expanded.covers(sh.Point(n[1], n[2])):
                    nodes.add(n)
        return nodes


def _same_layer_search(graph, start, layer: str, stop_nodes: set):
    """Dijkstra strictly on `layer`, halting expansion past non-capacitor target pads."""
    todo = [(0.0, start)]
    dist = {start: 0.0}
    prev = {}
    target_hit = None
    while todo:
        cost, u = heapq.heappop(todo)
        if cost > dist[u]:
            continue
        if u != start and u in stop_nodes:
            if target_hit is None or cost < target_hit[0]:
                target_hit = (cost, u)
            continue
        for nxt, (step, _) in sorted(graph.get(u, {}).items()):
            if nxt[0] != layer:
                continue
            cand = cost + step
            if cand < dist.get(nxt, math.inf):
                dist[nxt] = cand
                prev[nxt] = u
                heapq.heappush(todo, (cand, nxt))
    return dist, prev, target_hit


def _reconstruct(prev, end):
    nodes = [end]
    while nodes[-1] in prev:
        nodes.append(prev[nodes[-1]])
    return nodes[::-1]


def _measure_pad(ctx, index: _NetEscapeIndex, pad, role: str, max_escape_mm: float | None):
    land = pad_shape(pad)
    pad_span = max(pad.width_mm, pad.height_mm)
    layer = pad.layer
    vias = index.effective_vias(layer)

    connection_kind = "no_local_via"
    center_to_via_mm = None
    edge_to_via_mm = None
    escape_width_mm = None
    via_xy_mm = None
    via_pad_mm = None
    landing_layers: list[str] = []

    # 0. Through-hole capacitor lead acts as its own plated barrel.
    if pad.plated and pad.drill_mm > 0:
        pt = sh.Point(pad.x_mm, pad.y_mm)
        radius = min(pad.width_mm, pad.height_mm) / 2
        landings = [
            lyr
            for lyr in index.layers
            if lyr != layer and index._has_copper_on(lyr, pt, land, radius, exclude_pad=pad)
        ]
        connection_kind = "via_in_pad"
        center_to_via_mm = 0.0
        edge_to_via_mm = 0.0
        via_xy_mm = [round(pad.x_mm, 6), round(pad.y_mm, 6)]
        via_pad_mm = round(min(pad.width_mm, pad.height_mm), 6)
        landing_layers = landings
    else:
        # 1. Via-in-pad: effective via centre inside pad land.
        in_pad = [
            (math.dist((pad.x_mm, pad.y_mm), (v.x_mm, v.y_mm)), v.x_mm, v.y_mm, v, landings)
            for v, landings, pt, _ in vias
            if land.covers(pt)
        ]
        if in_pad:
            in_pad.sort(key=lambda r: (r[0], r[1], r[2]))
            c_dist, _, _, v, landings = in_pad[0]
            connection_kind = "via_in_pad"
            center_to_via_mm = round(c_dist, 6)
            edge_to_via_mm = 0.0
            via_xy_mm = [round(v.x_mm, 6), round(v.y_mm, 6)]
            via_pad_mm = round(v.pad_mm, 6)
            landing_layers = list(landings)
        else:
            # 2. Coplanar pour: pad flooded directly into a same-layer plane larger than the pad.
            plane = ctx.copper.plane(pad.net, layer)
            pour_hit = None
            if not plane.is_empty:
                for part in sh.get_parts(plane):
                    if part.area > 1.5 * land.area and land.intersection(part).area > _EPS:
                        pour_hit = part
                        break
            if pour_hit is not None:
                connection_kind = "coplanar_pour"
                edge_to_via_mm = 0.0
                solid = ctx.copper.solid(pad.net, layer)
                island = next(
                    (g for g in sh.get_parts(solid) if g.intersects(land)),
                    pour_hit,
                )
                island_vias = [
                    (math.dist((pad.x_mm, pad.y_mm), (v.x_mm, v.y_mm)), v.x_mm, v.y_mm, v, landings)
                    for v, landings, pt, disc in vias
                    if island.intersects(disc)
                ]
                if island_vias:
                    island_vias.sort(key=lambda r: (r[0], r[1], r[2]))
                    c_dist, _, _, v, landings = island_vias[0]
                    center_to_via_mm = round(c_dist, 6)
                    via_xy_mm = [round(v.x_mm, 6), round(v.y_mm, 6)]
                    via_pad_mm = round(v.pad_mm, 6)
                    landing_layers = list(landings)
            else:
                # 3. Trace (or direct annulus touch) to effective via on same layer.
                start = _point(layer, (pad.x_mm, pad.y_mm))
                stop_nodes = index.non_cap_target_nodes(layer)
                dist, prev, target_hit = _same_layer_search(index.graph, start, layer, stop_nodes)
                best = None

                # 3a. Direct via annulus overlap/touch with SMD pad (without a trace).
                for v, landings, _, disc in vias:
                    if land.intersects(disc):
                        c_dist = math.dist((pad.x_mm, pad.y_mm), (v.x_mm, v.y_mm))
                        cand = (0.0, c_dist, v.x_mm, v.y_mm, v, landings, v.pad_mm)
                        if best is None or cand[:4] < best[:4]:
                            best = cand

                # 3b. Same-layer trace path in centerline graph.
                for v, landings, _, disc in vias:
                    v_node = _point(layer, (v.x_mm, v.y_mm))
                    if v_node not in dist:
                        continue
                    path_nodes = _reconstruct(prev, v_node)
                    pts = [n[1:] for n in path_nodes]
                    if len(pts) >= 2:
                        exposed = sh.LineString(pts).difference(land).difference(disc)
                        e_len = float(exposed.length) if not exposed.is_empty else 0.0
                    else:
                        e_len = 0.0
                    widths = [
                        w
                        for u, w_node in pairwise(path_nodes)
                        if (w := index.graph[u][w_node][1]) is not None
                    ]
                    esc_w = min(widths) if widths else None
                    cand = (e_len, float(dist[v_node]), v.x_mm, v.y_mm, v, landings, esc_w)
                    if best is None or cand[:4] < best[:4]:
                        best = cand

                # 3c. Trace entering a same-layer pour island that hosts an effective via.
                if best is None and not plane.is_empty and len(dist) > 1:
                    plane_parts = list(sh.get_parts(plane))
                    for part in plane_parts:
                        host_vias = [
                            (v, landings, pt, disc)
                            for v, landings, pt, disc in vias
                            if part.intersects(disc)
                        ]
                        if not host_vias:
                            continue
                        entry_nodes = [
                            (d_val, node)
                            for node, d_val in dist.items()
                            if part.distance(sh.Point(node[1], node[2])) <= _EPS
                        ]
                        if not entry_nodes:
                            continue
                        entry_nodes.sort(key=lambda r: (r[0], r[1]))
                        entry_dist, entry_node = entry_nodes[0]
                        path_nodes = _reconstruct(prev, entry_node)
                        pts = [n[1:] for n in path_nodes]
                        trace_exposed = (
                            float(sh.LineString(pts).difference(land).difference(part).length)
                            if len(pts) >= 2
                            else 0.0
                        )
                        widths = [
                            w
                            for u, w_node in pairwise(path_nodes)
                            if (w := index.graph[u][w_node][1]) is not None
                        ]
                        esc_w = min(widths) if widths else None
                        for v, landings, _, _ in host_vias:
                            in_pour = math.dist(entry_node[1:], (v.x_mm, v.y_mm))
                            c_len = entry_dist + in_pour
                            e_len = trace_exposed
                            cand = (e_len, c_len, v.x_mm, v.y_mm, v, landings, esc_w)
                            if best is None or cand[:4] < best[:4]:
                                best = cand

                if best is not None:
                    e_len, c_len, _, _, v, landings, esc_w = best
                    connection_kind = "trace_to_via"
                    center_to_via_mm = round(c_len, 6)
                    edge_to_via_mm = round(e_len, 6)
                    escape_width_mm = round(esc_w, 6) if esc_w is not None else None
                    via_xy_mm = [round(v.x_mm, 6), round(v.y_mm, 6)]
                    via_pad_mm = round(v.pad_mm, 6)
                    landing_layers = list(landings)
                elif target_hit is not None:
                    # 4. Connected directly on the same layer to a non-capacitor target pad.
                    _, t_node = target_hit
                    path_nodes = _reconstruct(prev, t_node)
                    widths = [
                        w
                        for u, w_node in pairwise(path_nodes)
                        if (w := index.graph[u][w_node][1]) is not None
                    ]
                    connection_kind = "same_layer_direct"
                    escape_width_mm = round(min(widths), 6) if widths else None

    auto_limit_mm = round(max(pad_span, via_pad_mm or 0.0), 6)
    limit_mm = round(max_escape_mm, 6) if max_escape_mm is not None else auto_limit_mm
    issues: list[str] = []
    status = "pass"
    if connection_kind == "trace_to_via" and edge_to_via_mm is not None:
        if max_escape_mm is not None and edge_to_via_mm > max_escape_mm + _EPS:
            issues.append("escape_limit")
            status = "blocked"
        elif max_escape_mm is None and edge_to_via_mm > auto_limit_mm + _EPS:
            issues.append("long_escape")
            status = "review"
    elif connection_kind == "no_local_via":
        issues.append("no_local_via")
        status = "review"

    return dict(
        ref=pad.refdes,
        pin=pad.pin,
        pad=_pad_id(pad),
        role=role,
        net=pad.net,
        layer=layer,
        connection_kind=connection_kind,
        center_to_via_mm=center_to_via_mm,
        edge_to_via_mm=edge_to_via_mm,
        escape_width_mm=escape_width_mm,
        via_xy_mm=via_xy_mm,
        via_pad_mm=via_pad_mm,
        landing_layers=landing_layers,
        shared_via=False,
        shared_with=[],
        auto_limit_mm=auto_limit_mm,
        limit_mm=limit_mm,
        issues=issues,
        status=status,
    )


def evaluate(ctx, functional=None, *, max_escape_mm: float | None = None):
    """Audit per-pad decoupling escape geometry for bypass/decoupling capacitors."""
    if max_escape_mm is not None and (not math.isfinite(max_escape_mm) or max_escape_mm <= 0):
        raise ValueError("decap escape limit must be positive finite millimetres")
    discovered = _discover_capacitors(ctx, functional)
    net_indices: dict[str, _NetEscapeIndex] = {}

    def get_index(net: str) -> _NetEscapeIndex:
        if net not in net_indices:
            net_indices[net] = _NetEscapeIndex(ctx, net)
        return net_indices[net]

    capacitors = []
    all_pads = []
    for ref, info in sorted(discovered.items()):
        pads = sorted(ctx.pads_for(ref), key=lambda p: (p.pin, p.x_mm, p.y_mm))
        if len(pads) != 2:
            continue
        return_nets = ctx.grounds | info["return_nets"]
        measured = []
        for p in pads:
            role = "ground" if p.net in return_nets else "power"
            row = _measure_pad(ctx, get_index(p.net), p, role, max_escape_mm)
            measured.append(row)
            all_pads.append(row)
        # Deterministic pad order: power first, then ground, then pin number.
        measured.sort(key=lambda r: (0 if r["role"] == "power" else 1, r["pin"]))
        v0, v1 = measured[0]["via_xy_mm"], measured[1]["via_xy_mm"]
        pitch = round(math.dist(v0, v1), 6) if (v0 is not None and v1 is not None) else None
        cap_status = (
            "blocked"
            if any(r["status"] == "blocked" for r in measured)
            else "review"
            if any(r["status"] == "review" for r in measured)
            else "pass"
        )
        capacitors.append(
            dict(
                ref=ref,
                layer=ctx.layer(ref),
                via_pair_pitch_mm=pitch,
                pads=measured,
                status=cap_status,
            )
        )

    via_users: dict[tuple[str, float, float], list[dict]] = defaultdict(list)
    for row in all_pads:
        if row["via_xy_mm"] is not None:
            key = (row["net"], row["via_xy_mm"][0], row["via_xy_mm"][1])
            via_users[key].append(row)
    for group in via_users.values():
        if len(group) > 1:
            names = sorted(r["pad"] for r in group)
            for row in group:
                row["shared_via"] = True
                row["shared_with"] = [n for n in names if n != row["pad"]]

    status = (
        "blocked"
        if any(c["status"] == "blocked" for c in capacitors)
        else "review"
        if any(c["status"] == "review" for c in capacitors)
        else "pass"
    )
    return dict(
        capacitors=capacitors,
        pads=all_pads,
        max_escape_mm=max_escape_mm,
        status=status,
        scope=(
            "Per-pad decoupling escape length along fabricated same-layer copper to the nearest "
            "effective layer-transition via. Dimensionless review threshold scales with pad/via "
            "size unless --decap-escape-max-mm is supplied."
        ),
    )
