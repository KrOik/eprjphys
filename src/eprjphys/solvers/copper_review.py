"""Separate physical copper, pin-net intent, and documented internal links."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import combinations

import shapely as sh

from eprjphys.core.layout_limits import LAYOUT_LIMITS, use_layout_limits

from .layout_necks import check_necks
from .layout_returns import _is_shunt
from .progressive_hooks import check_solver_cancelled


def _links(ctx, cfg):
    known = {}
    for spec in cfg.get("internal_links", []):
        key = (spec["ref"], *sorted(map(str, spec["pins"])))
        known[key] = spec["evidence"]
    pads = defaultdict(list)
    for p in ctx.pads:
        pads[p.refdes, str(p.pin)].append(p)
    keys = set(known)
    for ref, part in ctx.parts.items():
        if (part.placement and part.placement.dnp) or (
            part.kind != "diode_esd" and not _is_shunt(ctx, part)
        ):
            continue
        groups = defaultdict(set)
        for p in ctx.pad_map[ref]:
            if p.net not in ctx.grounds | ctx.rails:
                groups[p.net].add(str(p.pin))
        for pins in groups.values():
            keys.update((ref, a, b) for a, b in combinations(sorted(pins), 2))
    for key in sorted(keys):
        ref, a, b = key
        evidence = known.get(key)
        item = dict(
            ref=ref,
            pins=[a, b],
            evidence=evidence,
            internal="documented" if evidence else "unconfirmed",
        )
        part = ctx.parts.get(ref)
        if (
            len(pads[ref, a]) != 1
            or len(pads[ref, b]) != 1
            or (part and part.placement and part.placement.dnp)
        ):
            yield dict(item, status="unresolved")
            continue
        p, q = pads[ref, a][0], pads[ref, b][0]
        item.update(nets=[p.net, q.net], xy_mm=[p.x_mm, p.y_mm])
        if p.net != q.net:
            yield dict(item, status="internal_net_conflict")
            continue
        path = ctx.copper.route(p, q)
        yield dict(
            item,
            status=("parallel_path" if evidence else "same_net_path")
            if path
            else "no_copper_path_found",
            copper_mm=round(path.length, 5) if path else None,
            layer_changes=path.hops if path else None,
        )


def _nearby_index(ctx):
    by_layer = defaultdict(list)
    for i, line in enumerate(ctx.board.traces):
        if line.net:
            by_layer[line.layer].append(
                (
                    line.net,
                    "trace",
                    i,
                    sh.LineString([line.start_mm, line.end_mm]).buffer(line.width_mm / 2),
                )
            )
    for (net, layer), pads in ctx.copper.pads.items():
        from .stitch_coverage import pad_shape

        for pad in pads:
            by_layer[layer].append((net, "pad", f"{pad.refdes}.{pad.pin}", pad_shape(pad)))
    return {layer: (rows, sh.STRtree([r[3] for r in rows])) for layer, rows in by_layer.items()}


def _nearby(index, net, layer, shape, radius):
    if layer not in index:
        return []
    rows, tree = index[layer]
    hits = []
    for i in tree.query(shape, predicate="dwithin", distance=radius):
        name, kind, ref, g = rows[i]
        if name != net:
            hits.append(dict(net=name, kind=kind, id=ref, gap_mm=round(g.distance(shape), 5)))
    return sorted(hits, key=lambda h: (h["gap_mm"], h["net"], str(h["id"])))[:3]


def _remnants(ctx, width):
    for net, layer in sorted(ctx.copper.fills):
        check_solver_cancelled()
        solid = ctx.copper.solid(net, layer)
        fill = ctx.copper.plane(net, layer)
        contacts = ctx.copper.contacts.get((net, layer), ())
        tree = sh.STRtree(contacts)
        for island in sh.get_parts(solid):
            if island.area <= 0 or not island.intersects(fill):
                continue
            if not len(tree.query(island, predicate="intersects")):
                yield "unanchored", net, layer, island
            # Closing the eroded core restores broad copper. Reject rounded
            # corner remnants and portions already reinforced by tracks.
            radius = width / 2
            core = island.buffer(-radius).buffer(radius + 1e-6)
            thin = island.difference(core).intersection(fill)
            for part in sh.get_parts(thin):
                if part.area < width * width * 0.10:
                    continue
                box = part.minimum_rotated_rectangle
                if box.geom_type != "Polygon":
                    continue
                lengths = [
                    sh.distance(sh.Point(a), sh.Point(b))
                    for a, b in zip(box.exterior.coords[:-1], box.exterior.coords[1:], strict=True)
                ]
                if max(lengths) >= 2 * width and min(lengths) <= width * 1.01:
                    yield "thin_extension", net, layer, part


def hazards(ctx, cfg):
    links = list(_links(ctx, cfg))
    limit = LAYOUT_LIMITS["LAY_POUR_NECK"]
    width = cfg.get("width_mm", limit.value)
    rows = []
    counts = dict(necks=0, thin_extensions=0, unanchored=0, parallel_paths=0, internal_conflicts=0)
    if ctx.copper.fills:
        idx = _nearby_index(ctx)
        with use_layout_limits(
            {**dict(LAYOUT_LIMITS), "LAY_POUR_NECK": replace(limit, value=width)}
        ):
            check_necks(ctx)
        for item in ctx.audit.findings:
            if item.rule_code != "LAY_POUR_NECK":
                continue
            pt = sh.Point(item.x_mm, item.y_mm)
            rows.append(
                dict(
                    kind="neck",
                    net=item.net,
                    layer=item.layer,
                    width_mm=item.measured,
                    xy_mm=list(pt.coords[0]),
                    evidence=item.evidence,
                    nearby=_nearby(idx, item.net, item.layer, pt, width * 2),
                )
            )
            counts["necks"] += 1
        for kind, net, layer, region in _remnants(ctx, width):
            rows.append(
                dict(
                    kind=kind,
                    net=net,
                    layer=layer,
                    area_mm2=round(region.area, 6),
                    xy_mm=list(region.representative_point().coords[0]),
                    bounds_mm=list(region.bounds),
                    nearby=_nearby(idx, net, layer, region, width * 2),
                )
            )
            counts["thin_extensions" if kind == "thin_extension" else kind] += 1
    unresolved = sum(x["internal"] == "unconfirmed" or x["status"] == "unresolved" for x in links)
    counts.update(
        parallel_paths=sum(x["status"] == "parallel_path" for x in links),
        internal_conflicts=sum(x["status"] == "internal_net_conflict" for x in links),
    )
    top = cfg.get("top_n", 20)
    links.sort(
        key=lambda x: (x["status"] != "internal_net_conflict", x["status"] != "parallel_path")
    )
    rows.sort(key=lambda r: (r.get("width_mm", float("inf")), -r.get("area_mm2", 0)))
    return dict(
        width_mm=width,
        counts=counts,
        findings=rows[:top],
        links=links[:top],
        unresolved=unresolved,
        omitted=max(0, len(rows) - top),
        links_omitted=max(0, len(links) - top),
        pour_layers=len(ctx.copper.fills),
        scope_note="已填铜几何筛查。邻近物只提供定位，未计算噪声。器件内部通路需独立证据，外部并联路径需复核。",
    )
