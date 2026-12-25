"""Grounded exposed-land via escape and conditional barrel-only estimates."""

import math
from collections import defaultdict

import shapely as sh

from .layout_model import ICS
from .layout_switching import _exposed
from .stitch_coverage import pad_shape


def _barrel(drill_mm, plating_m, span_mm):
    if not all(math.isfinite(x) and x > 0 for x in (drill_mm, plating_m, span_mm)):
        return None
    outer_r = 0.5 * drill_mm * 1e-3
    inner_r = max(outer_r - plating_m, 0.0)
    area = math.pi * (outer_r * outer_r - inner_r * inner_r)
    if area <= 0.0:
        return None
    return dict(
        area_mm2=area * 1e6,
        r_mohm=2.3e-8 * span_mm / area,
        theta_k_w=span_mm * 1e-3 / (385.0 * area),
    )


def evaluate(ctx):
    """Each layer is a separate sink scenario. Never sum overlapping spans."""
    out = []
    atlas = ctx.copper
    for ref, part in sorted(ctx.parts.items()):
        if part.kind not in ICS | {"active_discrete"}:
            continue
        for p in ctx.grounds_for(ref):
            if not _exposed(ctx, part, p):
                continue
            land = pad_shape(p)
            vias = []
            targets = defaultdict(list)
            for v, span in atlas.spans[p.net]:
                center = sh.Point(v.x_mm, v.y_mm)
                if v.is_tht_pad or p.layer not in span or not land.covers(center):
                    continue
                layers = []
                for layer in span:
                    if layer == p.layer:
                        continue
                    plane = atlas.plane(p.net, layer)
                    if plane.is_empty:
                        continue
                    contact = center.buffer(v.pad_mm / 2).difference(center.buffer(v.drill_mm / 2))
                    # Count a real connection to filled copper, not an isolated disc.
                    for island_id, island in enumerate(sh.get_parts(atlas.solid(p.net, layer))):
                        if (
                            not island.intersects(contact)
                            or island.intersection(contact).area < 1e-8
                        ):
                            continue
                        fill_area = island.intersection(plane).area
                        if fill_area <= max(1.0, 2 * math.pi * (v.pad_mm / 2) ** 2):
                            continue
                        length = abs(atlas.z[layer] - atlas.z[p.layer])
                        model = _barrel(v.drill_mm, v.plating_m, length)
                        layers.append(
                            dict(
                                layer=layer,
                                island=island_id,
                                plane_mm2=round(fill_area, 5),
                                span_mm=length,
                                barrel=model,
                            )
                        )
                        if model:
                            targets[layer, island_id].append(model)
                        break
                vias.append(
                    dict(
                        x_mm=v.x_mm,
                        y_mm=v.y_mm,
                        drill_mm=v.drill_mm,
                        plating_um=v.plating_m * 1e6,
                        land_mm=v.pad_mm,
                        drill_inside=land.covers(center.buffer(v.drill_mm / 2)),
                        destinations=layers,
                    )
                )
            sinks = []
            for (layer, idx), models in sorted(targets.items()):
                sinks.append(
                    dict(
                        layer=layer,
                        island=idx,
                        barrels=len(models),
                        parallel_mohm=1 / sum(1 / m["r_mohm"] for m in models),
                        parallel_k_w=1 / sum(1 / m["theta_k_w"] for m in models),
                    )
                )
            usable = sum(bool(x["destinations"]) for x in vias)
            centers = [sh.Point(x["x_mm"], x["y_mm"]) for x in vias]
            bores = sh.union_all(
                [
                    c.buffer(x["drill_mm"] / 2, quad_segs=48)
                    for c, x in zip(centers, vias, strict=True)
                ]
            )
            spacings = (c.distance(other) for i, c in enumerate(centers) for other in centers[:i])
            qualified = [c for c, x in zip(centers, vias, strict=True) if x["destinations"]]
            offset = (
                sh.MultiPoint(qualified).centroid.distance(land.centroid) if qualified else None
            )
            out.append(
                dict(
                    ref=ref,
                    pin=p.pin,
                    net=p.net,
                    layer=p.layer,
                    area_mm2=land.area,
                    drill_area_fraction=land.intersection(bores).area / land.area,
                    minimum_pitch_mm=min(spacings, default=None),
                    via_centroid_offset_mm=offset,
                    assumed_stackup=any(layer.assumed for layer in ctx.board.stackup)
                    or not any(layer.kind == "dielectric" for layer in ctx.board.stackup),
                    inside_count=len(vias),
                    connected_count=usable,
                    vias=vias,
                    sinks=sinks,
                    status="review"
                    if not usable
                    or usable < len(vias)
                    or not sinks
                    or any(not x["drill_inside"] for x in vias)
                    else "pass",
                    scope="Grounded exposed lands; via centres in pad. Independent isothermal sink "
                    "per connected layer/island. Assumed plating and stackup, copper 385 W/m/K, "
                    "2.3e-8 ohm m. Barrel only. No solder, spreading, package or ambient model. "
                    "Verify via-in-pad fill, cap and paste process separately.",
                )
            )
    return out
