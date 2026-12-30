"""Conditional parallel and layer-changing paths. Never issue thermal signoff."""

from __future__ import annotations

import math
from collections import defaultdict, deque

import numpy as np
import shapely as sh

from eprjphys.core.units import MIL_TO_MM, MM_TO_METERS
from eprjphys.solvers.analytical import ipc2152_approx_current_a
from eprjphys.solvers.stitch_coverage import pad_shape


def drilled(atlas, board, net, layer):
    levels = {name: i for i, name in enumerate(atlas.layers)}
    copper = atlas.solid(net, layer)
    if copper.is_empty:
        return []
    cx0, cy0, cx1, cy1 = copper.bounds
    lvl = levels[layer]
    pt_xy = []
    pt_r = []
    poly_holes = []
    for v in board.vias:
        if v.drill_mm <= 0:
            continue
        r = v.drill_mm * 0.5
        if v.x_mm + r < cx0 or v.x_mm - r > cx1 or v.y_mm + r < cy0 or v.y_mm - r > cy1:
            continue
        s_lvl = levels.get(v.start_layer, -1)
        e_lvl = levels.get(v.end_layer, math.inf)
        first, last = (s_lvl, e_lvl) if s_lvl <= e_lvl else (e_lvl, s_lvl)
        if first <= lvl <= last:
            pt_xy.append((v.x_mm, v.y_mm))
            pt_r.append(r)
    for p in board.pads:
        if p.drill_mm <= 0 or not p.plated:
            continue
        if p.drill_outline_mm:
            h = sh.Polygon(p.drill_outline_mm)
            hx0, hy0, hx1, hy1 = h.bounds
            if hx1 >= cx0 and hx0 <= cx1 and hy1 >= cy0 and hy0 <= cy1:
                poly_holes.append(h)
        else:
            r = p.drill_mm * 0.5
            if p.x_mm + r >= cx0 and p.x_mm - r <= cx1 and p.y_mm + r >= cy0 and p.y_mm - r <= cy1:
                pt_xy.append((p.x_mm, p.y_mm))
                pt_r.append(r)
    cand_holes = []
    if pt_xy:
        xy_arr = np.asarray(pt_xy, dtype=np.float64)
        r_arr = np.asarray(pt_r, dtype=np.float64)
        cand_holes.extend(sh.buffer(sh.points(xy_arr), r_arr).tolist())
    if poly_holes:
        cand_holes.extend(poly_holes)
    if cand_holes:
        parts = sh.get_parts(copper)
        hole_arr = np.asarray(cand_holes, dtype=object)
        if len(parts) > 1:
            hole_tree = sh.STRtree(hole_arr)
            pi_arr, hi_arr = hole_tree.query(parts, predicate="intersects")
            if len(pi_arr):
                by_part: dict[int, list[int]] = defaultdict(list)
                for p_idx, h_idx in zip(pi_arr.tolist(), hi_arr.tolist(), strict=True):
                    by_part[p_idx].append(h_idx)
                out_parts = []
                for idx_p, part in enumerate(parts):
                    sub_idx = by_part.get(idx_p)
                    if sub_idx:
                        diff_p = part.difference(sh.union_all(hole_arr[sub_idx]))
                        out_parts.extend(g for g in sh.get_parts(diff_p) if g.area > 0)
                    elif part.area > 0:
                        out_parts.append(part)
                return out_parts
            return [g for g in parts if g.area > 0]
        sh.prepare(copper)
        hits = hole_arr[sh.intersects(copper, hole_arr)]
        if len(hits):
            copper = copper.difference(sh.union_all(hits))
    return [g for g in sh.get_parts(copper) if g.area > 0]


def _as_pads(terminal):
    return (terminal,) if hasattr(terminal, "refdes") else tuple(terminal)


def _layer_pads(pads, layer):
    return [p for p in pads if p.layer == layer or (p.plated and p.drill_mm > 0)]


def _terminal_shape(pads, layer):
    shapes = [pad_shape(p) for p in _layer_pads(pads, layer)]
    return sh.union_all(shapes) if shapes else sh.GeometryCollection()


def assess(atlas, board, a, b, amps, rise, thickness, plating, probe, cache):
    """Parallel only for independent layer paths between both terminal lands.
    For series transfers retain one connected witness and account for its barrels.
    """
    a_pads, b_pads = _as_pads(a), _as_pads(b)
    stack = board.copper_layers()
    names = [s.name for s in stack]
    if not a_pads or not b_pads or len(names) < 2 or rise > 100 or not amps:
        return dict(status="unknown", reason="missing demand or unsupported stack/rise")
    net = a_pads[0].net
    links = defaultdict(set)
    sections = {}
    via_ports = {}
    terminal_ports = {}
    vias = {}
    via_keys_raw = []
    via_xy_raw = []
    via_r_raw = []
    for i, v in enumerate(board.vias):
        if v.net != net or v.drill_mm <= 0 or v.plating_m <= 0 or v.pad_mm <= v.drill_mm:
            continue
        if v.start_layer not in names or v.end_layer not in names:
            continue
        lo, hi = sorted((names.index(v.start_layer), names.index(v.end_layer)))
        key = f"v{i}"
        vias[key] = (v, lo, hi)
        via_keys_raw.append(key)
        via_xy_raw.append((v.x_mm, v.y_mm))
        via_r_raw.append(v.pad_mm * 0.5)
    if via_keys_raw:
        buffered_vias = sh.buffer(
            sh.points(np.asarray(via_xy_raw, dtype=np.float64)),
            np.asarray(via_r_raw, dtype=np.float64),
        )
        via_ports = dict(zip(via_keys_raw, buffered_vias.tolist(), strict=True))

    def link(x, y):
        links[x].add(y)
        links[y].add(x)

    def port_geom(port, layer):
        if port in ("a", "b"):
            return terminal_ports.get((port, layer), sh.GeometryCollection())
        return via_ports[port]

    def measure(key, x, y):
        i, shape = sections[key]
        metal = stack[i]
        inner = 0 < i < len(stack) - 1
        t = thickness.get(metal.name, metal.thickness_m * 1e6)
        px, py = port_geom(x, metal.name), port_geom(y, metal.name)
        if not math.isfinite(t) or t <= 0 or px.is_empty or py.is_empty or px.intersects(py):
            return None
        width, hint = probe(shape, px, py)
        unit = ipc2152_approx_current_a(t * MM_TO_METERS / MIL_TO_MM**2, rise, inner)
        capacity = min(17.5 if inner else 35, unit * width**0.725)
        return dict(
            layer=metal.name,
            copper_um=round(t, 6),
            internal=inner,
            thickness_source="override"
            if metal.name in thickness
            else "assumed"
            if metal.assumed
            else "stackup",
            width_mm=round(width, 5),
            neck_hint_mm=hint,
            capacity_a=round(capacity, 6),
            search_capped=width > 9.999,
        )

    for i, layer in enumerate(names):
        if (net, layer) not in cache:
            cache[net, layer] = drilled(atlas, board, net, layer)
        for port, pads in (("a", a_pads), ("b", b_pads)):
            geom = _terminal_shape(pads, layer)
            if not geom.is_empty:
                sh.prepare(geom)
                terminal_ports[port, layer] = geom
        layer_shapes = cache[net, layer]
        port_geoms = [
            (port, terminal_ports[port, layer])
            for port in ("a", "b")
            if (port, layer) in terminal_ports
        ]
        if port_geoms and len(layer_shapes) > 8:
            sec_tree = sh.STRtree(layer_shapes)
            for k, shape in enumerate(layer_shapes):
                sections[f"l{i}.{k}"] = i, shape
            for port, geom in port_geoms:
                for idx_s in sec_tree.query(geom, predicate="intersects"):
                    s_idx = int(idx_s)
                    if layer_shapes[s_idx].intersection(geom).area > 0:
                        link(f"l{i}.{s_idx}", port)
        else:
            for k, shape in enumerate(layer_shapes):
                key = f"l{i}.{k}"
                sections[key] = i, shape
                for port, geom in port_geoms:
                    if shape.intersects(geom) and shape.intersection(geom).area > 0:
                        link(key, port)
    direct = sorted(links["a"] & links["b"])
    branches = {}
    for k in direct:
        row = measure(k, "a", "b")
        if row and row["capacity_a"] > branches.get(row["layer"], {}).get("capacity_a", 0):
            branches[row["layer"]] = row
    out = dict(
        status="unknown",
        branches=list(branches.values()),
        scope="Layer corridors and plated spans only. Verify sharing, contacts and heating.",
    )
    if branches:
        total = sum(r["capacity_a"] for r in branches.values())
        for branch in branches.values():
            share = amps / len(branches)
            branch["equal_share_a"] = round(share, 6)
            branch["equal_share_margin_a"] = round(branch["capacity_a"] - share, 6)
            branch["min_width_equal_share_mm"] = round(
                (
                    share
                    / ipc2152_approx_current_a(
                        branch["copper_um"] * MM_TO_METERS / MIL_TO_MM**2, rise, branch["internal"]
                    )
                )
                ** (1 / 0.725),
                5,
            )
        out.update(
            status="review" if total + 1e-5 >= amps else "insufficient",
            model="independent_layers",
            ideal_sum_a=round(total, 6),
            ideal_margin_a=round(total - amps, 6),
            terminal_condition="Both lands inject on each layer. Verify barrels and division.",
        )
        return out
    # Resistive sharing between vias on a common pour cannot be inferred by
    # multiplying one route by the via count. Find a single route through islands.
    if vias and sections:
        via_keys = list(vias)
        via_geoms = np.asarray([via_ports[k] for k in via_keys], dtype=object)
        via_lo = np.asarray([vias[k][1] for k in via_keys], dtype=np.int32)
        via_hi = np.asarray([vias[k][2] for k in via_keys], dtype=np.int32)
        sec_keys = list(sections)
        sec_layers = np.asarray([sections[k][0] for k in sec_keys], dtype=np.int32)
        sec_geoms = np.asarray([sections[k][1] for k in sec_keys], dtype=object)
        via_tree = sh.STRtree(via_geoms)
        si_arr, vi_arr = via_tree.query(sec_geoms, predicate="intersects")
        if len(si_arr):
            span_ok = (via_lo[vi_arr] <= sec_layers[si_arr]) & (
                sec_layers[si_arr] <= via_hi[vi_arr]
            )
            si_arr = si_arr[span_ok]
            vi_arr = vi_arr[span_ok]
            if len(si_arr):
                areas = sh.area(sh.intersection(sec_geoms[si_arr], via_geoms[vi_arr]))
                pos = areas > 0.0
                for s_i, v_i in zip(si_arr[pos].tolist(), vi_arr[pos].tolist(), strict=True):
                    link(sec_keys[s_i], via_keys[v_i])
    prev = {"a": None}
    todo = deque(["a"])
    while todo and "b" not in prev:
        u = todo.popleft()
        for v in sorted(links[u]):
            if v not in prev:
                prev[v] = u
                todo.append(v)
    if "b" not in prev:
        return dict(out, reason="no continuous plated path")
    route = ["b"]
    while route[-1] != "a":
        route.append(prev[route[-1]])
    route.reverse()
    barrels = []
    spans = []
    caps = []
    for x, k, y in zip(route, route[1:], route[2:], strict=False):
        if k in sections:
            row = measure(k, x, y)
            if not row:
                return dict(out, reason="overlapping access lands or unknown metal")
            spans.append(row)
            caps.append(row["capacity_a"])
        else:
            v = vias[k][0]
            t = (plating or v.plating_m * 1e6) / 1000
            if t <= 0 or t >= v.drill_mm / 2:
                return dict(out, reason="invalid plating geometry")
            area = math.pi * t * (v.drill_mm - t)
            val = min(17.5, ipc2152_approx_current_a(area / MIL_TO_MM**2, rise, True))
            barrels.append(
                dict(
                    xy_mm=[v.x_mm, v.y_mm],
                    plating_um=round(t * 1000, 6),
                    source="override" if plating else "model",
                    wall_mm2=round(area, 7),
                    from_layer=names[sections[x][0]],
                    to_layer=names[sections[y][0]],
                    proxy_a=round(val, 6),
                )
            )
            caps.append(val)
    return dict(
        out,
        model="series_witness",
        spans=spans,
        barrels=barrels,
        witness_limit_a=round(min(caps), 6),
        status="review" if min(caps) >= amps else "insufficient",
        reason="One path only. Barrel uses an internal-strip proxy. Verify sharing and heat.",
    )
