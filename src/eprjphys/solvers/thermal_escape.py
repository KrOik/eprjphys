"""Exposed-land (GND and non-GND power tab/EPAD) via escape and barrel-only estimates."""

import math
from collections import defaultdict

import shapely as sh

from eprjphys.core.stackup_presets import COPPER_THERMAL_K_W_PER_MK

from .layout_model import ICS
from .layout_switching import _exposed
from .stitch_coverage import pad_shape


def _candidate_exposed_pads(ctx, ref):
    """Collect candidate pads on *ref* across both GND and non-GND nets (e.g. VOUT/VIN/Drain/SW)."""
    seen = set()
    pads = []

    def _add(p):
        key = (
            getattr(p, "pin", ""),
            getattr(p, "net", ""),
            getattr(p, "layer", ""),
            round(float(getattr(p, "x_mm", 0.0)), 4),
            round(float(getattr(p, "y_mm", 0.0)), 4),
        )
        if key not in seen:
            seen.add(key)
            pads.append(p)

    # Prefer full pad list on the component so non-GND power tabs/EPADs are covered
    pads_for = getattr(ctx, "pads_for", None)
    if callable(pads_for):
        for p in pads_for(ref):
            _add(p)
    else:
        board = getattr(ctx, "board", None)
        board_pads = getattr(board, "pads", None) if board is not None else None
        if board_pads:
            for p in board_pads:
                if getattr(p, "refdes", None) == ref:
                    _add(p)

    # Always include grounds_for(ref) for backward compatibility with minimal test contexts
    grounds_for = getattr(ctx, "grounds_for", None)
    if callable(grounds_for):
        for p in grounds_for(ref):
            _add(p)
    return pads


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
        theta_k_w=span_mm * 1e-3 / (COPPER_THERMAL_K_W_PER_MK * area),
    )


def compute_epad_via_wick_fraction(
    drill_area_fraction: float,
    *,
    capped_or_plugged: bool = False,
    wicking_multiplier: float = 1.0,
    max_wick_fraction: float = 0.95,
) -> float:
    """Compute solder wicking area loss fraction f_wick from EPAD via-in-pad drill coverage.

    Uncapped/unplugged thermal vias inside an exposed pad wick molten solder into the barrels,
    reducing effective solder contact area by at least the exposed drill area fraction.
    Capped/plugged/tented vias (VIPPO) prevent wicking and return 0.0.
    """
    if capped_or_plugged:
        return 0.0
    frac = float(drill_area_fraction)
    if not math.isfinite(frac) or frac <= 0.0:
        return 0.0
    mult = max(float(wicking_multiplier), 0.0)
    cap = min(max(float(max_wick_fraction), 0.0), 0.99)
    return min(frac * mult, cap)


def evaluate(ctx):
    """Each layer is a separate sink scenario. Never sum overlapping spans."""
    out = []
    atlas = ctx.copper
    layers_cache = {}
    for ref, part in sorted(ctx.parts.items()):
        if part.kind not in ICS | {"active_discrete"}:
            continue
        gnd_nets = set()
        grounds_for = getattr(ctx, "grounds_for", None)
        if callable(grounds_for):
            gnd_nets = {getattr(gp, "net", "") for gp in grounds_for(ref) if getattr(gp, "net", "")}
        for p in _candidate_exposed_pads(ctx, ref):
            if not getattr(p, "net", None) or not _exposed(ctx, part, p):
                continue
            land = pad_shape(p)
            vias = []
            targets = defaultdict(list)
            for v, span in atlas.spans.get(p.net, ()):
                center = sh.Point(v.x_mm, v.y_mm)
                if v.is_tht_pad or p.layer not in span or not land.covers(center):
                    continue
                layers = []
                for layer in span:
                    if layer == p.layer:
                        continue
                    key = (p.net, layer)
                    if key not in layers_cache:
                        plane = atlas.plane(*key)
                        islands = [] if plane.is_empty else sh.get_parts(atlas.solid(*key))
                        areas = [i.intersection(plane).area for i in islands]
                        layers_cache[key] = islands, sh.STRtree(islands), areas
                    islands, tree, areas = layers_cache[key]
                    if not len(islands):
                        continue
                    if v.pad_mm > v.drill_mm:
                        contact = center.buffer(v.pad_mm / 2).difference(
                            center.buffer(v.drill_mm / 2)
                        )
                    else:
                        # Padless / non-functional-pad-removed inner plane: barrel wall connects directly.
                        contact = center.buffer(max(v.drill_mm, 0.0) / 2 + 1e-4)
                    # Count a real connection to filled copper, not an isolated disc.
                    for index in sorted(tree.query(contact)):
                        island_id = int(index)
                        island = islands[island_id]
                        clipped = sh.clip_by_rect(island, *contact.bounds)
                        if not clipped.is_valid:
                            clipped = island
                        if clipped.intersection(contact).area < 1e-8:
                            continue
                        fill_area = areas[island_id]
                        if fill_area <= max(1.0, 2 * math.pi * (max(v.pad_mm, v.drill_mm) / 2) ** 2):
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
            drill_frac = land.intersection(bores).area / land.area if land.area > 0.0 else 0.0
            out.append(
                dict(
                    ref=ref,
                    pin=p.pin,
                    net=p.net,
                    is_ground_net=p.net in gnd_nets,
                    layer=p.layer,
                    area_mm2=land.area,
                    drill_area_fraction=drill_frac,
                    uncapped_wick_fraction=compute_epad_via_wick_fraction(drill_frac),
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
                    scope="Exposed lands & power tabs (GND and non-GND nets); via centres in pad. "
                    "Independent isothermal sink per connected layer/island. Assumed plating and "
                    "stackup, copper 385 W/m/K, 2.3e-8 ohm m. Barrel only. No solder, spreading, "
                    "package or ambient model. Verify via-in-pad fill, cap and paste process separately.",
                )
            )
    return out
