"""Read-only path-level ampacity screening. Never infer a thermal signoff from DRC."""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import shapely as sh
from shapely.ops import nearest_points

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.power_components import (
    ground_nets,
    identify_converter,
    nets,
    physical_parts,
    read_amps,
    series_model,
    stage_contacts,
)
from eprjphys.core.topology_parts import fuse_parts
from eprjphys.solvers import parallel_copper
from eprjphys.solvers.analytical import ipc2152_approx_current_a
from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads
from eprjphys.solvers.stitch_coverage import pad_shape


def _positive(x):
    v = float(x)
    if not math.isfinite(v) or v <= 0:
        raise ValueError("expected positive finite amperes, thickness or temperature rise")
    return v


def _terminal(p):
    return f"{p.refdes}.{p.pin}"


def _corridor(island, start, end):
    """Largest round probe that can travel continuously between terminal surfaces.

    The probe perimeter may touch a terminal (no artificial pad enlargement of the
    copper itself). This intentionally treats parallel branches as alternatives.
    """
    lo, hi = 0.0, 10.0
    witness = None
    for _ in range(15):
        width = (lo + hi) / 2
        radius = width / 2
        cores = sh.get_parts(island.buffer(-radius, quad_segs=16))
        a = [p for p in cores if p.distance(start) <= radius]
        if any(p.distance(end) <= radius for p in a):
            lo = width
        else:
            hi = width
            b = [p for p in cores if p.distance(end) <= radius]
            if a and b:
                x, y = nearest_points(sh.union_all(a), sh.union_all(b))
                witness = [round((x.x + y.x) / 2, 4), round((x.y + y.y) / 2, 4)]
    return lo, witness


def _assessment(atlas, board, a, b, amps, rise, copper_um, *, heating=False):
    layer = a.layer
    result = {
        "net": a.net,
        "from": _terminal(a),
        "to": _terminal(b),
        "layer": layer,
        "demand_a": amps,
        "status": "unknown",
    }
    if layer != b.layer:
        return dict(result, reason="layer change: check barrel plating and current sharing")
    layers = board.copper_layers()
    metal = next((s for s in layers if s.name == layer), None)
    if not metal or len(layers) < 2:
        return dict(result, reason="unknown stackup or layer order")
    inner = metal not in (layers[0], layers[-1])
    t = copper_um or metal.thickness_m * 1e6
    if not math.isfinite(t) or t <= 0:
        return dict(result, reason="missing copper thickness")
    result.update(
        copper_um=round(t, 4),
        internal=inner,
        thickness_source="override" if copper_um else "stackup",
        assumptions=list(metal.assumed),
    )
    if rise > 100 or (amps and amps > (17.5 if inner else 35)):
        return dict(result, reason="outside correlation range")
    unit = ipc2152_approx_current_a(t / 25.4 / 0.0254, rise, inner)
    required = (amps / unit) ** (1 / 0.725) if amps else None
    if required:
        result["required_mm"] = math.ceil(required * 1000) / 1000
        if required > 10:
            return dict(result, reason="required width outside correlation range")
    start, end = pad_shape(a), pad_shape(b)
    islands = [
        p
        for p in parallel_copper.drilled(atlas, board, a.net, layer)
        if p.intersection(start).area > 0 and p.intersection(end).area > 0
    ]
    if not islands:
        return dict(result, reason="no continuous single-layer copper; check opens and vias")
    (width, xy), island = max(
        ((_corridor(p, start, end), p) for p in islands), key=lambda pair: pair[0][0]
    )
    capacity = unit * width**0.725
    result.update(
        width_mm=round(width, 5),
        capacity_a=round(capacity, 4),
        search_capped=width > 9.999,
        neck_hint_mm=xy,
    )
    if amps is None:
        return dict(result, reason="missing current; capacity only")
    result["margin_a"] = round(capacity - amps, 4)
    if heating:
        from eprjphys.solvers.path_heating import local_heating

        result["local_heating"] = local_heating(
            island, start, end, demand_a=amps, copper_um=t, rise_c=rise
        )
    if width >= required:
        if metal.assumed and copper_um is None:
            return dict(result, reason="confirm assumed stackup")
        # The rim of a disk can just kiss a narrow terminal beside a wide pour.
        # Require the centre to enter both lands before granting a positive screen.
        if not any(
            core.intersects(start) and core.intersects(end)
            for island in islands
            for core in sh.get_parts(island.buffer(-required / 2, quad_segs=16))
        ):
            return dict(result, reason="terminal flare: measure local pad exits separately")
        return dict(result, status="pass")
    if width + 10 / 2**15 >= required:
        return dict(result, reason="at numerical resolution; add margin")
    return dict(
        result, status="fail", reason="insufficient continuous width; widen or verify parallel flow"
    )


def _rating(part):
    # Only explicit output fields. Part numbers, fuses and connector limits are not loads.
    attrs = {**part.device, **(part.placement.attributes if part.placement else {})}
    for name, value in attrs.items():
        key = re.sub(r"[\s_-]", "", name.lower())
        if key not in {
            "outputcurrent",
            "ratedoutputcurrent",
            "iout",
            "maxoutputcurrent",
            "输出电流",
        }:
            continue
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(m?A)\s*", str(value), re.I)
        if m and float(m[1]) > 0:
            return float(m[1]) * (0.001 if m[2].lower() == "ma" else 1), name
    # Accept a single leading current in a converter description, not embedded
    # numbers, quiescent current, current limits or multiple conflicting ratings.
    for key in ("Description", "description"):
        desc = str(attrs.get(key, ""))
        values = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(m?A)\b", desc, re.I)
        if (
            len(values) == 1
            and re.match(r"^\s*\d+(?:\.\d+)?\s*m?A\b", desc, re.I)
            and re.search(r"converter|regulator|step[- ](?:up|down)|LDO", desc, re.I)
            and not re.search(r"limit|peak|quiescent|switch current|inrush", desc, re.I)
        ):
            value, unit = values[0]
            if float(value) > 0:
                return float(value) * (0.001 if unit.lower() == "ma" else 1), desc
    return None, None


def _sheet_ratings(board, path):
    """Read only explicitly selected adjacent sheets. Never follow embedded paths."""
    from eprjphys.adapters.kicad_pcb import (
        _atoms,
        _child,
        _child_str,
        _children,
        _head,
        parse_sexpr,
    )

    root = next(
        (n for n in parse_sexpr(path.read_text(encoding="utf-8-sig")) if _head(n) == "kicad_sch"),
        None,
    )
    if not root:
        raise ValueError("invalid schematic")

    def props(s):
        return {v[0]: v[1] for p in _children(s, "property") if len(v := _atoms(p)) >= 2}

    libs = {
        s[1]: props(s) for s in _children(_child(root, "lib_symbols") or [], "symbol") if len(s) > 1
    }
    parts = {c.refdes: c for c in board.components}
    result = {}
    for symbol in _children(root, "symbol"):
        data = props(symbol)
        ref = data.get("Reference")
        if ref not in parts or not parts[ref].value or data.get("Value") != parts[ref].value:
            continue
        lib = libs.get(_child_str(symbol, "lib_id"), {})
        desc = data.get("Description") or lib.get("Description")
        if desc:
            result[ref] = desc
    return result


def screen_board(
    board: BoardGeometry,
    *,
    ratings=None,
    loads=None,
    paths=(),
    rise_c=10.0,
    copper_um=None,
    layer_um=None,
    plating_um=None,
    pinout=None,
    descriptions=None,
    heating=False,
):
    """Infer endpoints from converter topology or accept explicit same-net pad pairs."""
    rise = _positive(rise_c)
    if copper_um is not None:
        copper_um = _positive(copper_um)
    thickness = {level.name: copper_um for level in board.copper_layers()} if copper_um else {}
    for level, value in (layer_um or {}).items():
        if level not in {s.name for s in board.copper_layers()}:
            raise ValueError("unknown copper layer: " + level)
        thickness[level] = _positive(value)
    if plating_um is not None:
        plating_um = _positive(plating_um)
    islands = {}
    ratings = {ref: _positive(v) for ref, v in (ratings or {}).items()}
    loads = {ref: _positive(v) for ref, v in (loads or {}).items()}
    parts = physical_parts(board, fuse_parts(pinout or ProjectPinNetlist("", "pcb"), board))
    grounds = ground_nets(parts, board)
    attached = defaultdict(list)
    for part in parts.values():
        for net in sorted(nets(part)):
            attached[net].append(part)
    pads = layout_pads(board)
    atlas = CopperAtlas(board, pads)
    by_id = defaultdict(list)
    contacts = defaultdict(list)
    for p in pads:
        by_id[_terminal(p)].append(p)
        contacts[p.refdes, p.net].append(p)
    rows, stages, gaps = [], [], []
    used_loads = set()

    def add(role, a, b, current, source):
        row = _assessment(
            atlas, board, a, b, current, rise, thickness.get(a.layer), heating=heating
        )
        if (
            a.plated
            and a.drill_mm
            or b.plated
            and b.drill_mm
            or a.layer != b.layer
            or row.get("reason", "").startswith("no continuous")
        ):
            row["multilayer"] = parallel_copper.assess(
                atlas, board, a, b, current, rise, thickness, plating_um, _corridor, islands
            )
        rows.append(dict(row, role=role, source=source))

    for left, right, v in paths:
        if len(by_id[left]) != 1 or len(by_id[right]) != 1:
            raise ValueError(f"unknown or ambiguous pad pair {left}, {right}")
        a, b = by_id[left][0], by_id[right][0]
        if a.net != b.net or left == right:
            raise ValueError("explicit paths require distinct pads on one net")
        add("explicit", a, b, _positive(v), "specified path")

    converters = [identify_converter(part, attached, grounds) for part in parts.values()]
    coils = {s.coil for s in converters if s and s.coil}
    for part, stage in zip(parts.values(), converters, strict=True):
        if stage is None:
            continue
        ref = stage.ref
        origin = stage.terminal
        targets = []
        for dev in attached[stage.dst]:
            if dev.ref in {ref, origin} or dev.kind == "capacitor":
                continue
            current = loads.get(dev.ref, read_amps(dev, "supply_current"))
            if current and stage.ground_out in nets(dev):
                targets.append((dev.ref, current))
                used_loads.add(dev.ref)
        declared = sum(i for _, i in targets)
        rating, field = _rating(part)
        if rating is None and ref in (descriptions or {}):
            from dataclasses import replace

            rating, field = _rating(
                replace(part, placement=None, device={"Description": descriptions[ref]})
            )
        documented_rating = rating
        if ref in ratings:
            rating, field = ratings[ref], "specified design rating"
        amps = max(declared, rating or 0) or None
        source = f"{ref}: {field or 'unrated'}, declared loads {declared:g} A"
        stages.append(
            dict(
                asdict(stage),
                rating_a=rating,
                rating_source=field,
                documented_rating_a=documented_rating,
                loads=targets,
                scenarios_a=sorted(set(v for v in (declared, rating) if v)),
                design_a=amps,
                missing_load=not targets,
            )
        )
        if not amps:
            gaps.append(f"{ref}: missing current; specify --rating {ref}=AMPS")
        if rating and declared > rating:
            rows.append(
                dict(
                    role="source_limit",
                    source=ref,
                    status="fail",
                    demand_a=declared,
                    capacity_a=rating,
                    reason="loads exceed source rating",
                )
            )

        def pair(role, left, right, net, current, ref=ref, source=source):
            starts, ends = contacts[left, net], contacts[right, net]
            if left == ref and role in {"input_return", "load"}:
                starts = stage_contacts(
                    parts[left], starts, "ground" if role == "input_return" else "output"
                )
                if starts and len(ends) == 1:
                    for terminal in starts:
                        add(role, terminal, ends[0], current, source)
                    return
            if len(starts) != 1 or len(ends) != 1:
                gaps.append(f"{ref} {role}: ambiguous or missing contacts on {net}")
                return
            add(role, starts[0], ends[0], current, source)

        def reservoir(role, terminal, net, ground, current, ref=ref, source=source):
            candidates = [
                p
                for dev in attached[net]
                if dev.kind == "capacitor" and ground in nets(dev)
                for p in contacts[dev.ref, net]
            ]
            if not candidates:
                return None
            starts = contacts[terminal, net]
            if terminal == ref:
                starts = stage_contacts(
                    parts[terminal], starts, "input" if role == "input" else "output"
                )
            if not starts or (terminal != ref and len(starts) != 1):
                gaps.append(f"{ref} {role}: ambiguous source on {net}")
                return None
            choices = []
            for a in starts:
                paths_to_caps = []
                for b in candidates:
                    route = atlas.route_exact(a, b)
                    if route is None:
                        gaps.append(f"{_terminal(b)}: no route from {_terminal(a)}")
                    else:
                        paths_to_caps.append((route.length, b))
                if not paths_to_caps:
                    continue
                distance, b = min(paths_to_caps, key=lambda row: (row[0], _terminal(row[1])))
                choices.append((distance, b))
                add(role, a, b, current, source)
                rows[-1].update(
                    route_mm=round(distance, 4),
                    selection="nearest routed reservoir",
                    candidates=[_terminal(p) for p in candidates],
                )
                if len(starts) > 1:
                    rows[-1]["parallel_terminals"] = [_terminal(p) for p in starts]
                    rows[-1]["loading"] = (
                        "full demand per contact, independent scenarios; no sharing credit"
                    )
            if not choices:
                return None
            return min(choices, key=lambda row: (row[0], _terminal(row[1])))[1].refdes

        cap = reservoir("distribution_boundary", origin, stage.dst, stage.ground_out, amps)
        if not cap and not targets:
            gaps.append(f"{ref}: no load or routed output reservoir")
        for target, current in targets:
            pair("load", origin, target, stage.dst, current)
            if cap:
                pair("return", target, cap, stage.ground_out, current)
            else:
                pair("return", target, ref, stage.ground_out, current)
        if len(targets) > 1:
            gaps.append(f"{ref}: verify simultaneous sharing of common feeder and return sections")
        # Full output current is a conditional conduction envelope, not a waveform estimate.
        if stage.kind not in {"buck", "power_switch", "ldo"}:
            gaps.append(
                f"{ref}: input current needs conversion ratio and efficiency; use explicit paths"
            )
            continue
        supply = stage.high_side or ref
        bypass = reservoir("input", supply, stage.src, stage.ground_in, amps)
        if not bypass:
            gaps.append(f"{ref}: no local input reservoir; check upstream feed")
        if stage.switch and stage.coil:
            pair("switch_feed", supply, stage.coil, stage.switch, amps)
            if stage.low_side and stage.low_side != supply:
                pair("commutation", stage.low_side, stage.coil, stage.switch, amps)
        if bypass:
            pair("input_return", stage.low_side or ref, bypass, stage.ground_in, amps)

    # Walk single-ended distribution from rated connectors through unambiguous
    # passive series links. Never infer a load from a fuse or a connector rating.
    feeders = set()
    for ref in sorted(ratings.keys() - {s["ref"] for s in stages}):
        if ref not in parts or parts[ref].kind != "connector":
            continue
        returns = nets(parts[ref]) & grounds
        rails = nets(parts[ref]) - grounds
        if len(returns) != 1 or len(rails) != 1:
            continue
        feeders.add(ref)
        ground = next(iter(returns))
        todo = [(ref, next(iter(rails)))]
        seen = set()
        while todo:
            node, net = todo.pop()
            if net in seen:
                gaps.append(f"{ref}: multiple feed paths on {net}; verify sharing")
                continue
            seen.add(net)
            count = 0
            for dev in attached[net]:
                if dev.ref == node or dev.ref in coils:
                    continue
                other = nets(dev) - {net}
                link = len(other) == 1 and not other & grounds and series_model(dev)
                if link:
                    todo.append((dev.ref, next(iter(other))))
                elif ground not in other or dev.kind in {"capacitor", "resistor", "diode_esd"}:
                    continue
                count += 1
                demand = ratings[ref] if link else loads.get(dev.ref, ratings[ref])
                if not link:
                    used_loads.add(dev.ref)
                legs = [(node, dev.ref, net, "series" if link else "load")]
                if not link:
                    legs.append((dev.ref, ref, ground, "return"))
                    if demand > ratings[ref]:
                        rows.append(
                            dict(
                                role="source_limit",
                                source=ref,
                                status="fail",
                                demand_a=demand,
                                capacity_a=ratings[ref],
                                reason="load exceeds feeder rating",
                            )
                        )
                for src, dst, n, role in legs:
                    a, b = contacts[src, n], contacts[dst, n]
                    if len(a) == len(b) == 1:
                        add(role, a[0], b[0], demand, f"{ref}: specified feeder envelope")
                    else:
                        gaps.append(f"{src} to {dst}: ambiguous contacts on {n}")
            if count != 1:
                gaps.append(f"{node} on {net}: check missing load or branch sharing")
    unknown = (set(ratings) - {s["ref"] for s in stages} - feeders) | (set(loads) - used_loads)
    if unknown:
        gaps.append("unmatched overrides: " + ", ".join(sorted(unknown)))
    if not rows:
        gaps.append("no paths evaluated; supply --path FROM TO AMPS")
    statuses = {r["status"] for r in rows}
    status = (
        "fail" if "fail" in statuses else "unknown" if gaps or "unknown" in statuses else "pass"
    )
    return dict(
        schema="eprjphys.ampacity.v1",
        status=status,
        rise_c=rise,
        stages=stages,
        paths=rows,
        unresolved=gaps,
        layer_um=thickness,
        plating_um=plating_um,
        scope="Status uses the single-layer screen. Multilayer estimates are conditional, "
        "with no automatic waiver for current sharing, ripple or barrel heating.",
    )


def metal_arguments(parser):
    parser.add_argument(
        "--copper-um", type=float, help="Global copper thickness override, micrometres"
    )
    parser.add_argument(
        "--layer-um",
        action="append",
        default=[],
        metavar="LAYER=UM",
        help="Measured or specified layer thickness; overrides the global value",
    )
    parser.add_argument(
        "--plating-um", type=float, help="Conditional via wall thickness in micrometres"
    )


def add_arguments(parser):
    parser.add_argument("board", type=Path)
    parser.add_argument("--sheet", help="Adjacent KiCad schematic basename for part ratings")
    parser.add_argument("--rating", action="append", default=[], metavar="SOURCE=AMPS")
    parser.add_argument("--load", action="append", default=[], metavar="LOAD=AMPS")
    parser.add_argument(
        "--path", nargs=3, action="append", default=[], metavar=("FROM", "TO", "AMPS")
    )
    parser.add_argument("--rise-c", type=float, default=10.0)
    metal_arguments(parser)
    parser.add_argument(
        "--local-heating",
        action="store_true",
        help="Add a two-mesh, two-terminal incremental heating estimate without changing status.",
    )
    parser.add_argument("--strict", action="store_true", help="Return 1 on fail, 2 on unknown.")
    parser.add_argument("--pretty", action="store_true")


def execute(args):
    import json

    from eprjphys.adapters import load_board
    from eprjphys.adapters.jlc_schematic import extract_project_pinout

    def mapping(items):
        result = {}
        for item in items:
            ref, sep, val = item.partition("=")
            if not sep or not ref or ref in result:
                raise ValueError("expected unique REF=AMPS entries")
            result[ref] = _positive(val)
        return result

    from eprjphys.adapters.kicad_pcb import _resolve_source_path

    path = _resolve_source_path(args.board) if args.board.suffix == ".kicad_pro" else args.board
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    board = load_board(args.board)
    descriptions = {}
    if args.sheet:
        sheet = args.board.parent / args.sheet
        if (
            sheet.name != args.sheet
            or sheet.suffix != ".kicad_sch"
            or sheet.resolve().parent != args.board.resolve().parent
            or sheet.is_symlink()
        ):
            raise ValueError("sheet must be a local .kicad_sch basename")
        descriptions = _sheet_ratings(board, sheet)
    pinout = extract_project_pinout(args.board, board=board)
    report = screen_board(
        board,
        ratings=mapping(args.rating),
        loads=mapping(args.load),
        paths=args.path,
        rise_c=args.rise_c,
        copper_um=args.copper_um,
        layer_um=mapping(args.layer_um),
        plating_um=args.plating_um,
        pinout=pinout,
        descriptions=descriptions,
        heating=args.local_heating,
    )
    if digest is not None:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("board changed during ampacity screen")
        report["board_sha256"] = digest
    print(
        json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None, allow_nan=False)
    )
    return {"pass": 0, "fail": 1, "unknown": 2}[report["status"]] if args.strict else 0


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser()
    add_arguments(cli)
    raise SystemExit(execute(cli.parse_args()))
