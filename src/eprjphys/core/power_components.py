"""Power-stage recognition. Symbol functions describe pins; the PCB determines their nets."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace

from .net_classification import (
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from .passive_fields import quantity, resistance
from .topology_parts import ordered

# (typical VFB, nominal Hz or None for variable operation, topology).
# These are initializers, not recommended operating points or efficiency guarantees.
_CHIPS = {
    "MP1584": (0.8, None, "buck"),
    "MP2307": (0.925, 340e3, "buck"),
    "SY8113B": (0.6, 500e3, "buck"),
    "MT3608": (0.6, 1.2e6, "boost"),
    "TPS54331": (0.8, 570e3, "buck"),
    "TPS5430": (1.221, 500e3, "buck"),
    "TPS62160": (0.8, 2.25e6, "buck"),
    "LM2596": (1.23, 150e3, "buck"),
    "TPS61040": (1.233, None, "boost"),
    "TPS61023": (0.595, 1e6, "boost"),
}
_INPUT = re.compile(r"\+?(?:P?VIN|IN|VI|VLDOIN|VCCIN|V?INPUT|DCIN|VDC)\d*\+?$")
_OUTPUT = re.compile(r"\+?(?:V?OUT|V?OUTPUT|VO|VISO|LDOOUT)\d*\+?$")
_SWITCH = re.compile(r"(?:SW|VSW|LX|PHASE|PH|SWITCH)\d*$")
_FB = re.compile(r"(?:FB|VFB|FDBK|FEEDBACK|VSENSE|ADJ)\d*$")
_GND = re.compile(
    r"(?:[APSDIO]?GND(?:IN|OUT|ISO|I|O)?\d*|VSS[AQS]?\d*|COM|RTN|"
    r"-(?:VIN|VOUT|VI|VO)|(?:VIN|VOUT|VI|VO)-)$"
)
_LOAD = re.compile(
    r"(?:[ADP]?VDD|[ADP]?VCC|VCORE|VBAT|VIN|AVIN|VIO|VREF|VSUPPLY|VDDIO|VUSB)"
    r"[A-Z0-9]*$"
)
_ISOLATED = re.compile(r"ISOLAT(?:ED|ION)|ISO(?:LATED)?DC|B\d{4}S|隔离电源|隔离型")
_LDO = re.compile(r"LDO|1117|LM78\d\d|ME6211|XC6206|AP2112|线性稳压|低压差")
_EXCLUDE = re.compile(r"TVS|ESD|ZENER|稳压二极管|静电|瞬态抑制")


def normalized(pin):
    return re.sub(r"[\s_()]", "", pin.pin_name.upper()).split("/")[0]


def text(part):
    return " ".join((part.ref, part.model, part.value, part.symbol, *part.device.values())).upper()


def nets(part):
    return {p.net for p in part.pins if p.net}


def supply_contacts(board):
    """Select current-carrying terminals only when mixed functions share a copper net.

    A tied CE/EN pin or a Kelvin FB connection is not a parallel power contact.
    Missing functions retain the original all-pads behaviour.
    """
    parts = {c.refdes: c for c in board.components if c.pin_functions}
    groups = defaultdict(dict)
    for pad in board.pads:
        if pad.refdes in parts and pad.pin:
            name = parts[pad.refdes].pin_functions.get(pad.pin, "")
            groups[pad.refdes, pad.net][pad.pin] = re.sub(r"[\s_()]", "", name.upper()).split("/")[
                0
            ]
    result = {}
    for key, functions in groups.items():
        if len(functions) < 2:
            continue
        matched = [
            pin
            for pin, name in functions.items()
            if any(pattern.fullmatch(name) for pattern in (_INPUT, _OUTPUT, _SWITCH, _GND, _LOAD))
            or name in {"VBUS", "D", "S"}
        ]
        if matched and len(matched) < len(functions):
            result[key] = ordered(matched)
    return result


def physical_parts(board, parts):
    """Reject schematic-only conductors, DNP and stale layout mismatches for simulation."""
    if board is None:
        return parts
    pads = defaultdict(dict)
    for pad in board.pads:
        if pad.refdes and pad.pin and not is_unassigned_net_name(pad.net):
            pads[pad.refdes][pad.pin] = pad.net
    result = {}
    for ref, part in parts.items():
        if ref not in pads or (part.placement and part.placement.dnp):
            continue
        fixed = []
        for pin in part.pins:
            if pin.no_connect:
                continue
            numbers = (
                (pin.pin_number,)
                if pin.pin_number in pads[ref]
                else re.findall(r"[A-Za-z]+\d+", pin.pin_number)
            )
            fixed.extend(
                replace(pin, pin_number=k, net=pads[ref][k]) for k in numbers if k in pads[ref]
            )
        if fixed:
            result[ref] = replace(part, pins=tuple(fixed))
    return result


def ground_nets(parts, board):
    grounds = {
        n
        for part in parts.values()
        for n in nets(part)
        if is_ground_like_net(n) or re.search(r"(?:^|[_/])(?:[APD]?GND|VSS)\d*$", n, re.I)
    }
    grounds.update(
        pin.net
        for part in parts.values()
        for pin in part.pins
        if pin.net and _GND.fullmatch(normalized(pin))
    )
    if board is not None:
        grounds.update(n for n, v in board.nets.items() if v.is_ground)
    return grounds


def supply_pin(pin):
    return _LOAD.fullmatch(normalized(pin)) or pin.electrical_type in {"power", "power_in"}


def voltage(part, key):
    v = quantity(part.device.get(key, ""), "V(?:DC)?", bare=True)
    if v and 0.05 <= abs(v) <= 500:
        return v
    return None


def read_amps(part, key):
    v = quantity(part.device.get(key, ""), "A", bare=True)
    return v if v is not None and 0 <= v <= 1000 else None


def _chip(part):
    description = text(part)
    # A prefix followed by another digit denotes a different family member.
    return next((k for k in _CHIPS if re.search(rf"{k}(?!\d)", description)), None)


def other(part, net):
    pair = nets(part)
    if net in pair and len(pair) == 2:
        return next(iter(pair - {net}))
    return None


def resistor(part):
    return resistance(part.device.get("resistance") or part.device.get("value") or part.value)


def diode_ends(part):
    """Return (anode, cathode) only from explicit polarity, not a guess from pin order."""
    if not part.ref.upper().startswith("D") or _EXCLUDE.search(text(part)):
        return None
    anode = next((p.net for p in part.pins if normalized(p) in {"A", "ANODE", "+"}), None)
    cathode = next((p.net for p in part.pins if normalized(p) in {"C", "K", "CATHODE", "-"}), None)
    if anode and cathode and anode != cathode:
        return anode, cathode
    return None


def series_model(part):
    """A component must look like a *series* element and also be on a viable supply path."""
    if len(part.pins) != 2 or len(nets(part)) != 2:
        return None
    if part.kind == "resistor" or re.match(r"(?:RS|SHUNT)\d", part.ref, re.I):
        ohm = resistor(part)
        if ohm is not None and ohm <= 1:
            return "shunt", ohm, 0.3e-9
    if part.kind in {"inductor_bead", "fuse"}:
        dcr = resistance(part.device.get("dcr", ""))
        kind = "fuse" if part.kind == "fuse" else "bead"
        esl = quantity(part.device.get("esl", ""), "H", bare=True)
        if not esl or not 0 < esl < 1:
            esl = 0.5e-9 if kind == "fuse" else 2e-9
            if (
                (m := re.search(r"([\d.]+)\s*(?:Ω|ohms?)\s*@\s*([\d.]+)\s*MHz", text(part), re.I))
                and m[1].count(".") <= 1
                and m[2].count(".") <= 1
            ):
                z, f = quantity(m[1], "Ω", bare=True), quantity(m[2], "Hz", bare=True)
                if z and f and 0 < z <= 1e5 and 0.01 <= f <= 1e5:
                    esl = z / (6.283185307179586 * f * 1e6)
        return kind, dcr if dcr is not None else 0.05, esl
    if (
        part.kind == "diode_esd"
        and part.ref.upper().startswith("D")
        and not _EXCLUDE.search(text(part))
    ):
        return "diode", 0.0, 0.6e-9
    return None


@dataclass(frozen=True)
class Converter:
    ref: str
    src: str
    dst: str
    kind: str
    ground_in: str
    ground_out: str
    switch: str = ""
    coil: str = ""
    rectifier: str = ""
    high_side: str = ""
    low_side: str = ""

    @property
    def terminal(self):
        if self.kind == "buck":
            return self.coil or self.ref
        if self.kind == "boost" and self.rectifier:
            return self.rectifier
        return self.ref


def _returns(part, grounds):
    domain = ordered(nets(part) & grounds)
    if not domain:
        return "", ""
    if len(domain) == 1:
        return domain[0], domain[0]

    def named(aliases):
        return next((p.net for p in part.pins if p.net in domain and normalized(p) in aliases), "")

    gi = named({"GNDIN", "IGND", "GND1", "GNDI", "VIN-", "-VIN", "-VI", "VI-"})
    go = named({"GNDOUT", "OGND", "GNDO", "GND2", "GNDISO", "-VO", "-VOUT", "VOUT-", "VO-"})
    if (gi or go or _ISOLATED.search(text(part))) and len(domain) == 2:
        gi = gi or next((n for n in domain if n != go and n.upper() in {"GND", "GND1"}), "")
        gi = gi or next(n for n in domain if n != go)
        return gi, go or next(n for n in domain if n != gi)
    pgnd = named({"PGND", "GND"}) or next((n for n in domain if n.upper() == "GND"), domain[0])
    return pgnd, pgnd


def identify_converter(part, attached, grounds):
    """Distinguish a buck's output inductor from a boost's *input* inductor."""
    if part.kind not in {"power_converter", "power_switch", "transceiver_ic", "mcu_soc"}:
        return None
    description = text(part)
    chip = _chip(part)
    gi, go = _returns(part, grounds)
    live = [p for p in part.pins if p.net and p.net not in grounds]

    def ports(pattern):
        return ordered(p.net for p in live if pattern.fullmatch(normalized(p)))

    inputs, outputs, switches = ports(_INPUT), ports(_OUTPUT), ports(_SWITCH)
    hint = chip or part.converter or _LDO.search(description) or _ISOLATED.search(description)
    if not hint and not (inputs and (switches or outputs)):
        return None
    if not inputs:
        inputs = ordered(p.net for p in live if normalized(p) in {"VDD", "VCC", "AVIN"})
    if not switches and (chip or "BUCK" in description or "BOOST" in description):
        switches = ordered(
            p.net for p in live if re.search(r"(?:^|[/_])(?:SW|LX|PH)\d*(?:$|_)", p.net, re.I)
        )
        if not switches and chip == "LM2596":
            switches = outputs or ordered(p.net for p in live if normalized(p) == "OUTPUT")
    if not inputs and hint:
        supplies = ordered(
            p.net
            for p in live
            if is_power_or_supply_net(p.net) and p.net not in {*outputs, *switches}
        )
        if len(supplies) == 1:
            inputs = supplies
        elif len(supplies) == 2 and _LDO.search(description):
            ranked = sorted(supplies, key=lambda n: guess_voltage_from_net_name(n) or 0)
            if (guess_voltage_from_net_name(ranked[1]) or 0) > (
                guess_voltage_from_net_name(ranked[0]) or 0
            ):
                inputs, outputs = (ranked[1],), (ranked[0],)
    if len(inputs) != 1 or not gi:
        return None
    src = inputs[0]
    if len(switches) > 1:
        return None
    if switches:
        sw = switches[0]
        if sw == src or gi != go:
            return None
        coils = [
            c
            for c in attached[sw]
            if c.kind == "inductor_bead"
            and other(c, sw)
            and not c.ref.upper().startswith("FB")
            and not re.search("磁珠|FERRITE", text(c))
        ]
        coils = [c for c in coils if other(c, sw) not in grounds]
        if len(coils) != 1:
            return None
        coil = coils[0]
        far = other(coil, sw)
        diodes = [
            c
            for c in attached[sw]
            if c.kind == "diode_esd"
            and c.ref.upper().startswith("D")
            and not _EXCLUDE.search(text(c))
        ]
        mos = [c for c in attached[sw] if c.ref.upper().startswith("Q")]
        if far == src:
            rects = [
                c
                for c in (*diodes, *mos)
                if any(
                    n != sw
                    and n != src
                    and n not in grounds
                    and (not diode_ends(c) or diode_ends(c) == (sw, n))
                    and (
                        n in outputs or is_power_or_supply_net(n) or (other(c, sw) and not outputs)
                    )
                    for n in nets(c)
                )
            ]
            if len(rects) > 1 or (chip and _CHIPS[chip][2] == "buck"):
                return None
            rect = rects[0] if rects else None
            dsts = ordered(n for n in outputs if n not in {sw, src})
            if not dsts and rect:
                dsts = ordered(
                    n
                    for n in nets(rect) - {sw, src} - grounds
                    if is_power_or_supply_net(n) or len(nets(rect)) == 2
                )
            if len(dsts) != 1 or (rect and dsts[0] not in nets(rect)):
                return None
            if not rect and (chip in {"TPS61040", "MT3608"} or diodes):
                return None
            low = next((c.ref for c in mos if gi in nets(c)), part.ref)
            return Converter(
                part.ref,
                src,
                dsts[0],
                "boost",
                gi,
                go,
                sw,
                coil.ref,
                rect.ref if rect else "",
                low_side=low,
            )
        if outputs and far not in outputs and sw not in outputs:
            return None
        if chip and _CHIPS[chip][2] == "boost":
            return None
        rect = next(
            (
                c.ref
                for c in diodes
                if gi in nets(c) and (not diode_ends(c) or diode_ends(c) == (gi, sw))
            ),
            "",
        )
        high = next((c.ref for c in mos if src in nets(c)), part.ref)
        low = next((c.ref for c in mos if gi in nets(c)), rect or part.ref)
        # A missing external catch diode is not evidence of an internal synchronous FET.
        if low == part.ref and (
            chip in {"TPS54331", "TPS5430", "MP1584", "LM2596"}
            or any(gi in nets(c) for c in diodes)
        ):
            low = ""
        return Converter(part.ref, src, far, "buck", gi, go, sw, coil.ref, rect, high, low)
    if len(outputs) != 1 or src == outputs[0]:
        return None
    if gi != go:
        return Converter(part.ref, src, outputs[0], "isolated", gi, go)
    if chip or _ISOLATED.search(description) or part.kind == "power_switch":
        return None
    # A packaged DC/DC module can expose only its input and output ports.
    # Do not invent internal switches or magnetic coupling for such a module.
    down = re.search("BUCK|STEP[- ]?DOWN|降压", description)
    up = re.search("BOOST|STEP[- ]?UP|升压", description)
    if down or up:
        if down and up:
            return None
        return Converter(part.ref, src, outputs[0], "buck" if down else "boost", gi, go)
    if re.search(r"DC[-/ ]?DC|PMIC|SWITCHING|开关电源", description):
        return None
    if not hint and not ports(_FB):
        return None
    return Converter(part.ref, src, outputs[0], "ldo", gi, go)


def _divider(part, stage, attached):
    fbs = ordered(p.net for p in part.pins if p.net and _FB.fullmatch(normalized(p)))
    if len(fbs) != 1:
        return None
    fb = fbs[0]
    if fb in {stage.dst, stage.ground_out}:
        return None
    # Never choose an arbitrary divider arm among alternative fitted resistors.
    arms = defaultdict(list)
    for c in attached[fb]:
        if c.kind != "resistor":
            continue
        r = resistor(c)
        if not r or r > 100e6:
            return None
        arms[other(c, fb)].append((c.ref, r))
    if set(arms) != {stage.dst, stage.ground_out}:
        return None

    def parallel(rows):
        return 1 / sum(1 / r for _, r in rows)

    high, low = arms[stage.dst], arms[stage.ground_out]
    return parallel(high) / parallel(low), "+".join(x for x, _ in high), "+".join(x for x, _ in low)


def output_voltage(part, stage, attached):
    explicit = voltage(part, "output_voltage")
    chip = _chip(part)
    ref = voltage(part, "feedback_voltage") or (_CHIPS[chip][0] if chip else None)
    by_name = guess_voltage_from_net_name(stage.dst)
    divider = _divider(part, stage, attached)
    if explicit:
        return explicit, "high", "output_voltage field"
    if ref and divider:
        ratio, high, low = divider
        value = round(ref * (1 + ratio), 8)
        if 0.1 <= value <= 500:
            note = f"FB: {chip or 'field'} {ref:g} V * (1 + {high}/{low}) = {value:g} V"
            if by_name and abs(value - by_name) > abs(by_name) * 0.07:
                return value, "low", f"{note}; conflicting net label {by_name:g} V"
            return value, "high", note
    desc = text(part)
    if m := re.search(
        r"(?:1117|LM2596\w{0,2}|AP2112K?)[-_ ](?:ADJ[-_ ])?(\d\.\d|12|5)(?!\d)", desc
    ):
        return float(m[1]), "medium", "fixed-output part suffix"
    if m := re.search(r"(?:ME6211C|XC6206P)(\d\d)", desc):
        return int(m[1]) / 10, "medium", "fixed-output part suffix"
    if by_name:
        return by_name, "medium", "output rail label"
    if divider:
        return None, "low", "unknown feedback reference; check divider"
    return None, "low", "missing VOUT or unambiguous feedback divider"


def converter_defaults(part):
    chip = _chip(part)
    efficiency = quantity(part.device.get("efficiency", ""), "%", bare=True)
    if efficiency and 0 < efficiency <= 1 and "%" not in part.device["efficiency"]:
        efficiency *= 100
    freq = quantity(part.device.get("switching_frequency", ""), "Hz", bare=True)
    if not freq or not 100 <= freq <= 1e9:
        freq = (_CHIPS[chip][1] if chip else None) or 500e3
    if not efficiency or not 0 < efficiency <= 100:
        efficiency = None
    return efficiency, freq
