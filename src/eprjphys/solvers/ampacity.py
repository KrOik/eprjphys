"""Read-only path-level ampacity screening. Never infer a thermal signoff from DRC."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import asdict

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
from eprjphys.core.units import MIL_TO_MM, MM_TO_METERS
from eprjphys.solvers import parallel_copper
from eprjphys.solvers.analytical import ipc2152_approx_current_a
from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads
from eprjphys.solvers.stitch_coverage import pad_shape


def positive(x):
    """Validate and return a positive finite float for ampacity inputs."""
    v = float(x)
    if not math.isfinite(v) or v <= 0:
        raise ValueError("expected positive finite amperes, thickness or temperature rise")
    return v


positive_float = positive
_positive = positive


def _terminal(p):
    return f"{p.refdes}.{p.pin}"


def _as_pads(terminal):
    return (terminal,) if hasattr(terminal, "refdes") else tuple(terminal)


def _resolve_terminal(by_id, token):
    pads = tuple(by_id.get(token, ()))
    if not pads:
        raise ValueError(f"unknown terminal {token}")
    pad_nets = {p.net for p in pads}
    if len(pad_nets) != 1 or not next(iter(pad_nets)):
        raise ValueError(f"ambiguous terminal {token}")
    return pads


def _layer_pads(pads, layer):
    return [p for p in pads if p.layer == layer or (p.plated and p.drill_mm > 0)]


def _primary_layer(a_pads, b_pads, stack_names):
    if not stack_names:
        return a_pads[0].layer, []
    a_layers = [level for level in stack_names if _layer_pads(a_pads, level)]
    b_layers = [level for level in stack_names if _layer_pads(b_pads, level)]
    common = [level for level in stack_names if level in a_layers and level in b_layers]
    if not common:
        return a_pads[0].layer, []
    all_a = {p.layer for p in a_pads}
    all_b = {p.layer for p in b_pads}
    if len(all_a) == 1 and all_a == all_b and next(iter(all_a)) in common:
        return next(iter(all_a)), common
    a_native = {p.layer for p in a_pads if p.layer in common}
    b_native = {p.layer for p in b_pads if p.layer in common}
    common_native = [level for level in common if level in a_native and level in b_native]
    outer = {stack_names[0], stack_names[-1]}
    for pool in (
        [level for level in common_native if level in outer],
        common_native,
        [level for level in common if level in outer],
        common,
    ):
        if pool:
            return pool[0], common
    return common[0], common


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
    a_pads, b_pads = _as_pads(a), _as_pads(b)
    layers = board.copper_layers()
    stack_names = [s.name for s in layers]
    layer, common_layers = _primary_layer(a_pads, b_pads, stack_names)
    start_union = sh.union_all([pad_shape(p) for p in a_pads])
    end_union = sh.union_all([pad_shape(p) for p in b_pads])
    result = {
        "net": a_pads[0].net,
        "from": _terminal(a_pads[0]),
        "to": _terminal(b_pads[0]),
        "layer": layer,
        "demand_a": amps,
        "status": "unknown",
    }
    if not start_union.is_empty and not end_union.is_empty:
        pad_gap = float(start_union.distance(end_union))
        if math.isfinite(pad_gap):
            result["pad_gap_mm"] = round(pad_gap, 3)
    is_multi_pad = len(a_pads) > 1 or len(b_pads) > 1
    if is_multi_pad:
        result["terminal_pads"] = [len(a_pads), len(b_pads)]
    a_layers = [level for level in stack_names if _layer_pads(a_pads, level)]
    b_layers = [level for level in stack_names if _layer_pads(b_pads, level)]
    if len(layers) < 2 or not a_layers or not b_layers:
        return dict(result, reason="unknown stackup or layer order")
    if not common_layers:
        return dict(result, reason="layer change: check barrel plating and current sharing")
    metal = next((s for s in layers if s.name == layer), None)
    if not metal:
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
    unit = ipc2152_approx_current_a(t * MM_TO_METERS / MIL_TO_MM**2, rise, inner)
    required = (amps / unit) ** (1 / 0.725) if amps else None
    if required:
        result["required_mm"] = math.ceil(required * 1000) / 1000
        if required > 10:
            return dict(result, reason="required width outside correlation range")
    a_layer_pads = _layer_pads(a_pads, layer)
    b_layer_pads = _layer_pads(b_pads, layer)
    start = sh.union_all([pad_shape(p) for p in a_layer_pads])
    end = sh.union_all([pad_shape(p) for p in b_layer_pads])
    islands = [
        p
        for p in parallel_copper.drilled(atlas, board, a_pads[0].net, layer)
        if p.intersection(start).area > 0 and p.intersection(end).area > 0
    ]
    if not islands:
        if is_multi_pad:
            result["connected_pads"] = [0, 0]
        return dict(result, reason="no continuous single-layer copper; check opens and vias")
    (width, xy), island = max(
        ((_corridor(p, start, end), p) for p in islands), key=lambda pair: pair[0][0]
    )
    if is_multi_pad:
        n_a = sum(1 for p in a_layer_pads if island.intersection(pad_shape(p)).area > 0)
        n_b = sum(1 for p in b_layer_pads if island.intersection(pad_shape(p)).area > 0)
        result["connected_pads"] = [n_a, n_b]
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


def _pulse_assess_row(
    atlas,
    board,
    a_pads,
    b_pads,
    row,
    *,
    waveform,
    ambient_temp_c,
    tg_temp_c,
    include_coupled,
):
    """Evaluate opt-in pulse heating on a screened path without steady-state 35 A / 100 C caps."""
    from eprjphys.solvers.pulse_heating import (
        screen_conductor_adiabatic,
        screen_trace_pulse,
        screen_via_pulse,
    )

    if waveform is None:
        return {
            "status": "unknown",
            "verdict": "unknown",
            "regime": "unknown",
            "reason": "missing pulse current or I^2*t",
        }

    width_mm = row.get("width_mm")
    copper_um = row.get("copper_um")
    internal = bool(row.get("internal", False))
    neck_hint = row.get("neck_hint_mm")

    # If steady-state returned early due to 35 A / 17.5 A / 100 C correlation caps,
    # still measure the single-layer corridor width directly for pulse screening.
    if width_mm is None and copper_um is not None and row.get("layer"):
        layer = row["layer"]
        a_layer_pads = _layer_pads(a_pads, layer)
        b_layer_pads = _layer_pads(b_pads, layer)
        if a_layer_pads and b_layer_pads:
            start = sh.union_all([pad_shape(p) for p in a_layer_pads])
            end = sh.union_all([pad_shape(p) for p in b_layer_pads])
            islands = [
                p
                for p in parallel_copper.drilled(atlas, board, a_pads[0].net, layer)
                if p.intersection(start).area > 0 and p.intersection(end).area > 0
            ]
            if islands:
                (width_val, xy), _ = max(
                    ((_corridor(p, start, end), p) for p in islands),
                    key=lambda pair: pair[0][0],
                )
                if width_val > 0.0:
                    width_mm = round(width_val, 5)
                    neck_hint = xy

    if width_mm is not None and width_mm > 0.0 and copper_um is not None and copper_um > 0.0:
        report = screen_trace_pulse(
            width_mm=width_mm,
            copper_um=copper_um,
            waveform=waveform,
            internal=internal,
            ambient_temp_c=ambient_temp_c,
            tg_temp_c=tg_temp_c,
            include_coupled=include_coupled,
            neck_hint_mm=neck_hint,
        )
        return report.to_dict()

    # Fallback to multilayer witness spans and via barrels when no single-layer path exists.
    ml = row.get("multilayer")
    if isinstance(ml, dict):
        candidates = []
        for span in ml.get("spans", ()):
            sw = span.get("width_mm")
            st = span.get("copper_um")
            if sw and sw > 0.0 and st and st > 0.0:
                area_m2 = sw * MM_TO_METERS * st * 1.0e-6
                candidates.append(
                    (
                        area_m2,
                        "trace",
                        span,
                    )
                )
        for barrel in ml.get("barrels", ()):
            wall_mm2 = barrel.get("wall_mm2")
            if wall_mm2 and wall_mm2 > 0.0:
                area_m2 = wall_mm2 * 1.0e-6
                candidates.append((area_m2, "via", barrel))
        if candidates:
            area_m2, kind, spec = min(candidates, key=lambda item: item[0])
            if kind == "trace":
                report = screen_trace_pulse(
                    width_mm=spec["width_mm"],
                    copper_um=spec["copper_um"],
                    waveform=waveform,
                    internal=bool(spec.get("internal", False)),
                    ambient_temp_c=ambient_temp_c,
                    tg_temp_c=tg_temp_c,
                    include_coupled=include_coupled,
                    neck_hint_mm=spec.get("neck_hint_mm"),
                )
                return report.to_dict()
            # Reconstruct drill diameter from wall_mm2 = pi * t * (d - t) -> d = wall_mm2/(pi*t) + t
            p_um = float(spec.get("plating_um", 20.0))
            t_mm = p_um * 1.0e-3
            d_mm = float(spec["wall_mm2"]) / (math.pi * t_mm) + t_mm if t_mm > 0.0 else 0.0
            if d_mm > 0.0 and p_um > 0.0:
                report = screen_via_pulse(
                    drill_mm=d_mm,
                    plating_um=p_um,
                    waveform=waveform,
                    ambient_temp_c=ambient_temp_c,
                    tg_temp_c=tg_temp_c,
                    include_coupled=include_coupled,
                )
                return report.to_dict()
            ad = screen_conductor_adiabatic(
                area_m2,
                waveform,
                conductor_kind="via",
                ambient_temp_c=ambient_temp_c,
                tg_temp_c=tg_temp_c,
            )
            return {
                "conductor_kind": "via",
                "waveform_kind": waveform.kind,
                "area_mm2": round(area_m2 * 1.0e6, 6),
                "action_integral_a2s": round(ad.action_integral_a2s, 6),
                "ambient_temp_c": round(ambient_temp_c, 3),
                "tg_temp_c": round(tg_temp_c, 3),
                "melt_temp_c": round(ad.melt_temp_c, 3),
                "regime": ad.regime,
                "verdict": ad.verdict,
                "status": ad.verdict,
                "adiabatic": ad.to_dict(),
            }

    return {
        "status": "unknown",
        "verdict": "unknown",
        "regime": "unknown",
        "reason": row.get("reason", "no continuous copper for pulse screening"),
    }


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


def sheet_ratings(board, path):
    """Read only explicitly selected adjacent sheets. Never follow embedded paths."""
    from eprjphys.formats.kicad_sexpr import (
        atoms as _atoms,
    )
    from eprjphys.formats.kicad_sexpr import (
        child as _child,
    )
    from eprjphys.formats.kicad_sexpr import (
        child_str as _child_str,
    )
    from eprjphys.formats.kicad_sexpr import (
        children as _children,
    )
    from eprjphys.formats.kicad_sexpr import (
        head as _head,
    )
    from eprjphys.formats.kicad_sexpr import (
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


_sheet_ratings = sheet_ratings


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
    pulse_current_a=None,
    pulse_duration_s=None,
    pulse_i2t_a2s=None,
    pulse_ambient_c=25.0,
    pulse_tg_c=135.0,
    pulse_coupled=True,
    pulse_period_s=None,
    pulse_count=None,
):
    """Infer endpoints from converter topology or accept explicit same-net pad pairs."""
    rise = _positive(rise_c)
    pulse_enabled = any(
        v is not None
        for v in (pulse_current_a, pulse_duration_s, pulse_i2t_a2s, pulse_period_s, pulse_count)
    )
    pulse_wf_global = None
    if pulse_enabled:
        from eprjphys.solvers.pulse_heating import PulseWaveform

        if pulse_current_a is not None:
            pulse_current_a = _positive(pulse_current_a)
        if pulse_duration_s is not None:
            pulse_duration_s = _positive(pulse_duration_s)
        if pulse_i2t_a2s is not None:
            pulse_i2t_a2s = _positive(pulse_i2t_a2s)
        if pulse_period_s is not None:
            pulse_period_s = _positive(pulse_period_s)
        if pulse_count is not None:
            if isinstance(pulse_count, bool):
                raise ValueError("pulse_count must be an integer >= 1")
            try:
                pulse_count = int(pulse_count)
            except (TypeError, ValueError) as exc:
                raise ValueError("pulse_count must be an integer >= 1") from exc
            if pulse_count < 1:
                raise ValueError("pulse_count must be >= 1")
        if pulse_current_a is not None and pulse_i2t_a2s is not None:
            raise ValueError("specify either pulse_current_a or pulse_i2t_a2s, not both")
        if pulse_current_a is not None and pulse_duration_s is None:
            raise ValueError("pulse_current_a requires pulse_duration_s")
        if pulse_period_s is not None or pulse_count is not None:
            if pulse_i2t_a2s is not None:
                raise ValueError("pulse_period_s / pulse_count cannot be combined with pulse_i2t_a2s")
            if pulse_duration_s is None:
                raise ValueError("pulse_period_s / pulse_count require pulse_duration_s")
            if pulse_count is not None and pulse_count > 1 and pulse_period_s is None:
                raise ValueError("pulse_count > 1 requires pulse_period_s")
            if pulse_period_s is not None and pulse_duration_s > pulse_period_s * (1.0 + 1.0e-12):
                raise ValueError("pulse_duration_s must be <= pulse_period_s")
        pulse_ambient_c = float(pulse_ambient_c)
        pulse_tg_c = float(pulse_tg_c)
        if not math.isfinite(pulse_ambient_c) or not math.isfinite(pulse_tg_c):
            raise ValueError("pulse_ambient_c and pulse_tg_c must be finite")
        if pulse_i2t_a2s is not None:
            pulse_wf_global = PulseWaveform.from_action_integral(
                pulse_i2t_a2s, duration_s=pulse_duration_s
            )
        elif pulse_current_a is not None and pulse_duration_s is not None:
            if pulse_period_s is not None:
                pulse_wf_global = PulseWaveform.pulse_train(
                    pulse_current_a,
                    pulse_duration_s,
                    period_s=pulse_period_s,
                    n_pulses=pulse_count or 1,
                )
            else:
                pulse_wf_global = PulseWaveform.rectangular(pulse_current_a, pulse_duration_s)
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

    stack_names = [s.name for s in board.copper_layers()]
    explicit_paths = []

    def _unique_terminal_reps(pad_list):
        grouped = defaultdict(list)
        for p in pad_list:
            tok = _terminal(p)
            if len({q.net for q in by_id[tok]}) != 1:
                return []
            grouped[tok].append(p)
        return [grouped[tok][0] for tok in sorted(grouped)]

    def add(role, a, b, current, source):
        a_pads, b_pads = _as_pads(a), _as_pads(b)
        layer, common_layers = _primary_layer(a_pads, b_pads, stack_names)
        row = _assessment(
            atlas, board, a_pads, b_pads, current, rise, thickness.get(layer), heating=heating
        )
        has_pth = any(p.plated and p.drill_mm for p in (*a_pads, *b_pads))
        if (
            has_pth
            or (len(stack_names) >= 2 and len(common_layers) != 1)
            or row.get("reason", "").startswith("no continuous")
        ):
            row["multilayer"] = parallel_copper.assess(
                atlas,
                board,
                a_pads,
                b_pads,
                current,
                rise,
                thickness,
                plating_um,
                _corridor,
                islands,
            )
        if pulse_enabled:
            from eprjphys.solvers.pulse_heating import PulseWaveform

            wf = pulse_wf_global
            if wf is None and pulse_duration_s is not None and current is not None:
                if pulse_period_s is not None:
                    wf = PulseWaveform.pulse_train(
                        current,
                        pulse_duration_s,
                        period_s=pulse_period_s,
                        n_pulses=pulse_count or 1,
                    )
                else:
                    wf = PulseWaveform.rectangular(current, pulse_duration_s)
            row["pulse_heating"] = _pulse_assess_row(
                atlas,
                board,
                a_pads,
                b_pads,
                row,
                waveform=wf,
                ambient_temp_c=pulse_ambient_c,
                tg_temp_c=pulse_tg_c,
                include_coupled=bool(pulse_coupled),
            )
        rows.append(dict(row, role=role, source=source))

    for left, right, v in paths:
        a_pads = _resolve_terminal(by_id, left)
        b_pads = _resolve_terminal(by_id, right)
        if a_pads[0].net != b_pads[0].net or left == right:
            raise ValueError("explicit paths require distinct pads on one net")
        add("explicit", a_pads, b_pads, _positive(v), "specified path")
        explicit_paths.append(
            (
                a_pads[0].net,
                frozenset({left, right}),
                left,
                right,
                a_pads[0].refdes,
                b_pads[0].refdes,
            )
        )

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
            starts = _unique_terminal_reps(contacts[left, net])
            ends = _unique_terminal_reps(contacts[right, net])
            if left == ref and role in {"input_return", "load"}:
                starts = stage_contacts(
                    parts[left], starts, "ground" if role == "input_return" else "output"
                )
                if starts and len(ends) == 1:
                    end_pads = by_id[_terminal(ends[0])]
                    for terminal in starts:
                        add(role, by_id[_terminal(terminal)], end_pads, current, source)
                    return
            if len(starts) != 1 or len(ends) != 1:
                gaps.append(f"{ref} {role}: ambiguous or missing contacts on {net}")
                return
            add(role, by_id[_terminal(starts[0])], by_id[_terminal(ends[0])], current, source)

        def reservoir(role, terminal, net, ground, current, ref=ref, source=source):
            candidates = [
                p
                for dev in attached[net]
                if dev.kind == "capacitor" and ground in nets(dev)
                for p in _unique_terminal_reps(contacts[dev.ref, net])
            ]
            if not candidates:
                return None
            starts = _unique_terminal_reps(contacts[terminal, net])
            if terminal == ref:
                starts = stage_contacts(
                    parts[terminal], starts, "input" if role == "input" else "output"
                )
            if not starts or (terminal != ref and len(starts) != 1):
                gaps.append(f"{ref} {role}: ambiguous source on {net}")
                return None
            choices = []
            for a in starts:
                a_pads = by_id[_terminal(a)]
                paths_to_caps = []
                for b in candidates:
                    b_pads = by_id[_terminal(b)]
                    routes = [
                        r.length
                        for pa in a_pads
                        for pb in b_pads
                        if (r := atlas.route_exact(pa, pb)) is not None
                    ]
                    if not routes:
                        gaps.append(f"{_terminal(b)}: no route from {_terminal(a)}")
                    else:
                        paths_to_caps.append((min(routes), b))
                if not paths_to_caps:
                    continue
                distance, b = min(paths_to_caps, key=lambda row: (row[0], _terminal(row[1])))
                choices.append((distance, b))
                add(role, a_pads, by_id[_terminal(b)], current, source)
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
            supply_ref = (
                stage.coil if stage.kind == "boost" and stage.coil else (stage.high_side or ref)
            )
            in_reps = _unique_terminal_reps(contacts[supply_ref, stage.src])
            if supply_ref == ref:
                in_reps = stage_contacts(parts[ref], in_reps, "input")
            in_terms = [_terminal(p) for p in in_reps]

            rtn_ref = stage.low_side or ref
            ret_reps = _unique_terminal_reps(contacts[rtn_ref, stage.ground_in])
            if rtn_ref == ref:
                ret_reps = stage_contacts(parts[ref], ret_reps, "ground")
            ret_terms = [_terminal(p) for p in ret_reps]

            matched = []
            seen_matched = set()
            missing_nets = []

            def _record_match(
                ep_net, ep_left, ep_right, _seen=seen_matched, _out=matched
            ):
                key = (ep_net, ep_left, ep_right)
                if key not in _seen:
                    _seen.add(key)
                    _out.append({"net": ep_net, "from": ep_left, "to": ep_right})

            if not in_terms:
                missing_nets.append(stage.src)
            else:
                for term in in_terms:
                    hits = [
                        (ep_net, ep_left, ep_right)
                        for ep_net, endpoints, ep_left, ep_right, ra, rb in explicit_paths
                        if ep_net == stage.src and term in endpoints and ra != rb
                    ]
                    if hits:
                        for hit in hits:
                            _record_match(*hit)
                    else:
                        missing_nets.append(stage.src)

            if not ret_terms:
                missing_nets.append(stage.ground_in)
            else:
                for term in ret_terms:
                    hits = [
                        (ep_net, ep_left, ep_right)
                        for ep_net, endpoints, ep_left, ep_right, ra, rb in explicit_paths
                        if ep_net == stage.ground_in and term in endpoints and ra != rb
                    ]
                    if hits:
                        for hit in hits:
                            _record_match(*hit)
                    else:
                        missing_nets.append(stage.ground_in)

            if stage.switch and stage.coil:
                coil_sw_terms = {
                    _terminal(p)
                    for p in _unique_terminal_reps(contacts[stage.coil, stage.switch])
                }
                sw_peers = [
                    peer
                    for peer in dict.fromkeys(
                        (supply_ref, stage.low_side or (ref if stage.kind == "boost" else ""))
                    )
                    if peer and peer != stage.coil
                ]
                for peer_ref in sw_peers:
                    peer_terms = {
                        _terminal(p)
                        for p in _unique_terminal_reps(contacts[peer_ref, stage.switch])
                    }
                    hits = [
                        (ep_net, ep_left, ep_right)
                        for ep_net, endpoints, ep_left, ep_right, _, _ in explicit_paths
                        if ep_net == stage.switch
                        and (endpoints & coil_sw_terms)
                        and (endpoints & peer_terms)
                    ]
                    if coil_sw_terms and peer_terms and hits:
                        for hit in hits:
                            _record_match(*hit)
                    else:
                        missing_nets.append(stage.switch)

            if in_terms and ret_terms and not missing_nets:
                stages[-1]["input_coverage"] = "explicit_paths"
                stages[-1]["explicit_input_paths"] = sorted(
                    matched, key=lambda r: (r["net"], r["from"], r["to"])
                )
            elif matched:
                missing_label = ", ".join(sorted(set(missing_nets)))
                gaps.append(
                    f"{ref}: input current needs conversion ratio and efficiency; "
                    f"missing explicit paths on {missing_label}"
                )
            else:
                gaps.append(
                    f"{ref}: input current needs conversion ratio and efficiency; "
                    "use explicit paths"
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
                    a = _unique_terminal_reps(contacts[src, n])
                    b = _unique_terminal_reps(contacts[dst, n])
                    if len(a) == len(b) == 1:
                        add(
                            role,
                            by_id[_terminal(a[0])],
                            by_id[_terminal(b[0])],
                            demand,
                            f"{ref}: specified feeder envelope",
                        )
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
    report = dict(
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
    if pulse_enabled:
        pulse_rows = [r["pulse_heating"] for r in rows if "pulse_heating" in r]
        pulse_statuses = {p.get("status", "unknown") for p in pulse_rows}
        pulse_status = (
            "fail"
            if "fail" in pulse_statuses
            else "unknown"
            if not pulse_rows or "unknown" in pulse_statuses
            else "pass"
        )
        regime_rank = {"melt_risk": 3, "tg_exceeded": 2, "safe": 1, "unknown": 0}
        worst_regime = (
            max(
                (p.get("regime", "unknown") for p in pulse_rows),
                key=lambda reg: regime_rank.get(reg, 0),
            )
            if pulse_rows
            else "unknown"
        )
        adiabatic_peaks = [
            p["adiabatic"]["peak_temp_c"]
            for p in pulse_rows
            if isinstance(p.get("adiabatic"), dict) and p["adiabatic"].get("peak_temp_c") is not None
        ]
        coupled_peaks = [
            p["coupled_transient"]["peak_temp_c"]
            for p in pulse_rows
            if isinstance(p.get("coupled_transient"), dict)
            and p["coupled_transient"].get("peak_temp_c") is not None
        ]
        report["pulse_screening"] = {
            "enabled": True,
            "status": pulse_status,
            "worst_regime": worst_regime,
            "max_adiabatic_peak_temp_c": max(adiabatic_peaks) if adiabatic_peaks else None,
            "max_coupled_peak_temp_c": max(coupled_peaks) if coupled_peaks else None,
            "inputs": {
                "pulse_current_a": pulse_current_a,
                "pulse_duration_s": pulse_duration_s,
                "pulse_i2t_a2s": pulse_i2t_a2s,
                "ambient_temp_c": pulse_ambient_c,
                "tg_temp_c": pulse_tg_c,
                "coupled": bool(pulse_coupled),
                **(
                    {"pulse_period_s": pulse_period_s}
                    if pulse_period_s is not None
                    else {}
                ),
                **(
                    {"pulse_count": pulse_count}
                    if pulse_count is not None
                    else {}
                ),
            },
            "scope": (
                "Opt-in pulse heating and melting screen. Bypasses steady-state 35 A / 17.5 A / "
                "100 C correlation caps and never waives steady-state DC ampacity failures."
            ),
        }
    return report
