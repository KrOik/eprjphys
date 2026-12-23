"""Evidence-backed, offline v0.2 draft. Data rows are validated by the intent schema."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
from decimal import Decimal
from math import isfinite
from time import perf_counter

from .ir import Component, copper_layer_z_mm
from .net_classification import guess_voltage_from_net_name, is_power_or_supply_net
from .observability import get_active_timing_collector
from .ota_registry import get_ota_compiled, get_ota_domain
from .passive_fields import capacitor_fields, reactive, resistance
from .power_components import (
    converter_defaults,
    diode_ends,
    ground_nets,
    identify_converter,
    is_external_power_entry_ref,
    nets,
    normalized,
    output_voltage,
    physical_parts,
    read_amps,
    series_model,
    supply_pin,
    text,
    voltage,
)
from .telemetry import bucket_count, get_telemetry_tracker
from .topology_parts import ordered


@dataclass
class Draft:
    rails: list = field(default_factory=list)
    regulators: list = field(default_factory=list)
    loads: list = field(default_factory=list)
    series_links: list = field(default_factory=list)
    models: dict = field(default_factory=dict)
    analysis: dict = field(default_factory=dict)
    provenance: list = field(default_factory=list)
    ground_nets: list = field(default_factory=list)

    def record(self, subject, confidence, basis):
        self.provenance.append(f"{subject} [confidence={confidence}] {basis}")


def _track(stage, start, count):
    elapsed = (perf_counter() - start) * 1000
    if collector := get_active_timing_collector():
        collector.record_phase(stage, elapsed)
    get_telemetry_tracker().track(
        "solver." + stage,
        surface="solver",
        duration_ms=elapsed,
        properties={"components_bucket": bucket_count(count)},
        status="ok",
    )


_SOC_FPGA_RE = re.compile(
    r"FPGA|\bSOC\b|RK35\d\d|IMX[678]|ALLWINNER|H61[68]|A133|T113|XC7[AZK]|EP4CE|GW[12]\w|ZYNQ"
)
_CORE_RAIL_RE = re.compile(r"VDD_(?:CPU|NPU|GPU|LOG)|VCORE|VCCINT")
_DDR_RE = re.compile(r"LPDDR|DDR[2345]|SDRAM|MT41K|MT53|W9825")
_RF_WIFI_BLE_RE = re.compile(
    r"ESP32|ESP8266|CH592|CH582|NRF5[23]|RTL872\d|AP62\d\d|BL602|CC26\d\d|WI-?FI|\bBLE\b"
)
_ETH_PHY_RE = re.compile(
    r"RTL8211|RTL8201|LAN8720|YT85[123]1|DP83848|KSZ8081|W5500|ETHERNET.*PHY"
)
_AUDIO_RE = re.compile(
    r"ES83(?:88|11)|WM8978|TLV320|MAX98357|HT6872|NS4150|PAM8403|TPA311\d|"
    r"AUDIO.*(?:CODEC|AMP)|音频功放|音频编解码"
)
_MCU_RE = re.compile(
    r"STM32|GD32|CH32|ATMEGA|STC(?:89|15|32)|RP2040|MM32|HC32|APM32|N32G|LPC\d|MSP430|SAMD\d"
)
_USB_UART_RE = re.compile(
    r"CH34[013]|CP210\d|FT232|PL2303|FE1\.1S|SL2\.1A|GL850|USB[-_ ]?UART|USB转串口"
)
_FLASH_MEM_RE = re.compile(r"W25Q|GD25Q|MX25L|AT24C|EMMC|SPI[-_ ]?FLASH")
_LOGIC_SENSOR_RE = re.compile(
    r"74LVC|74HC|SN74|GS8558|LM358|OPA\d|TL07\d|INA2(?:26|19|40)|"
    r"SHT[34]\d|MPU6050|ICM[-_ ]?\d|BMP280|BME[26]80|FUSB302|CH224"
)


def _source(part, net, entry):
    """Do not promote an expansion connector on a regulator output to a second driver."""
    pins = {normalized(p) for p in part.pins if p.net == net}
    desc = text(part)
    label = net.upper()
    volts_guess = guess_voltage_from_net_name(net)
    usb = (
        "VBUS" in pins
        or "VBUS" in label
        or (
            ("USB" in desc or "TYPE-C" in desc or part.ref.upper().startswith("USB"))
            and (
                label in {"+5V", "5V", "+5V0", "5V0", "VBUS"}
                or ("USB" in label and (volts_guess is None or abs(volts_guess - 5.0) <= 0.5))
            )
        )
    )
    dc = bool(
        re.search(r"\bDC[-_ ]?(?:\d+|JACK|IN)|BARREL|电源插座|XT30|XT60|POWER[-_ ]?IN", desc)
    )
    power_pin = bool(pins & {"VIN", "VCC", "+", "DCIN", "VBAT", "VSYS", "VBUS"})
    volts_field = voltage(part, "output_voltage") or voltage(part, "input_voltage")
    if not (usb or dc or power_pin or is_power_or_supply_net(net) or volts_field):
        return None
    kind = (
        "usb_vbus"
        if usb
        else "dc_jack"
        if dc
        else ("entry_connector" if is_external_power_entry_ref(part.ref) else "connector")
    )
    score = 0 if usb or dc else 2 if re.match(r"H\d", part.ref, re.I) else 1
    if volts_field:
        return score, volts_field, "high", kind + " voltage field"
    volts = volts_guess
    if usb:
        return (
            score,
            volts or 5.0,
            "medium",
            kind + " label or USB default; check negotiated voltage",
        )
    if label.endswith("VBAT") and score == 2:
        return score, 3.0, "low", "optional backup connector, assumed 3 V; check battery"
    if volts:
        return score, volts, "medium", kind + " + supply label"
    return score, 12.0 if dc else 5.0, "low", kind + " assumed voltage; check input"


def _load_prior(part, net):
    """Return (typical_a, category_reason) offline prior by recognized IC functional category."""
    label = text(part)
    net_upper = net.upper()
    ota = get_ota_domain("load_priors")
    ota_priors = ota.get("current_priors_a") or {}
    ota_cats = get_ota_compiled("load_priors").get("category_patterns") or {}

    if net_upper.endswith("VBAT") and part.kind == "mcu_soc":
        return ota_priors.get("backup_vbat", 2e-6), "backup domain prior"

    # Check custom / extended OTA category patterns first
    for cat, patterns in ota_cats.items():
        if any(p.search(label) for p in patterns):
            if cat in ota_priors:
                return ota_priors[cat], f"OTA {cat} prior"
            # If OTA extends a built-in category pattern, map to its built-in prior
            builtin_map = {
                "soc_core": (0.5, "SoC/AP core prior"),
                "soc_fpga": (0.35, "SoC/FPGA logic prior"),
                "ddr": (0.25, "DDR memory prior"),
                "rf_wifi_ble": (0.12, "Wi-Fi/BLE RF prior"),
                "eth_phy": (0.08, "Ethernet PHY prior"),
                "audio": (0.06, "audio codec/amp prior"),
                "mcu": (0.035, "MCU active prior"),
                "usb_uart": (0.02, "USB-UART/bridge prior"),
                "flash_mem": (0.015, "SPI Flash/memory prior"),
                "logic_sensor": (0.005, "logic/analog/sensor prior"),
            }
            if cat in builtin_map:
                return builtin_map[cat]
            return 0.05, f"OTA {cat} prior"

    if _SOC_FPGA_RE.search(label):
        if _CORE_RAIL_RE.search(net_upper):
            return ota_priors.get("soc_core", 0.5), "SoC/AP core prior"
        return ota_priors.get("soc_fpga", 0.35), "SoC/FPGA logic prior"
    if _DDR_RE.search(label):
        return ota_priors.get("ddr", 0.25), "DDR memory prior"
    if _RF_WIFI_BLE_RE.search(label):
        return ota_priors.get("rf_wifi_ble", 0.12), "Wi-Fi/BLE RF prior"
    if _ETH_PHY_RE.search(label):
        return ota_priors.get("eth_phy", 0.08), "Ethernet PHY prior"
    if _AUDIO_RE.search(label):
        return ota_priors.get("audio", 0.06), "audio codec/amp prior"
    if _MCU_RE.search(label):
        return ota_priors.get("mcu", 0.035), "MCU active prior"
    if _USB_UART_RE.search(label):
        return ota_priors.get("usb_uart", 0.02), "USB-UART/bridge prior"
    if _FLASH_MEM_RE.search(label):
        return ota_priors.get("flash_mem", 0.015), "SPI Flash/memory prior"
    if _LOGIC_SENSOR_RE.search(label):
        return ota_priors.get("logic_sensor", 0.005), "logic/analog/sensor prior"
    if part.kind == "mcu_soc":
        return ota_priors.get("digital_ic", 0.08), "digital IC prior"
    return ota_priors.get("peripheral_ic", 0.01), "peripheral IC prior"


def _split_current(amps: float, count: int, index: int) -> float:
    """Share a declared total in decimal units, spreading leftover units across rails."""
    if not isfinite(amps) or amps < 0:
        raise ValueError("Load current must be finite and non-negative")
    if count == 1 or not amps:
        return amps
    total = Decimal(str(amps))
    unit = (total / count).adjusted() - 5  # six significant digits per share
    whole, remainder = divmod(total.scaleb(-unit), count)
    extra = min(Decimal(1), max(Decimal(0), remainder - index))
    return float((whole + extra).scaleb(unit))


def _load(part, net, domain, pin_count, index=0):
    """The power-tree load is a DC operating point; the step is incremental, not added twice."""
    backup = net.upper().endswith("VBAT") and part.kind == "mcu_soc"
    typical, reason = _load_prior(part, net)
    ota = get_ota_domain("load_priors")
    step_ratio = ota.get("step_ratio", 0.5)
    slew_ratio = ota.get("slew_ratio", 10.0)
    declared = None if backup else read_amps(part, "supply_current")
    current = declared if declared is not None else typical
    current = _split_current(current, pin_count, index)
    step = None if backup else read_amps(part, "load_step")
    if step is not None:
        step = _split_current(step, pin_count, index)
    else:
        step = float(f"{current * step_ratio:.15g}")
    row = dict(refdes=part.ref, net=net, current_a=current, ground_net=domain)
    if step:
        # 0.1 us ramp prior. Never treat this as a measured transient.
        row["load_step"] = dict(step_a=step, slew_a_per_us=float(f"{step * slew_ratio:.15g}"))
    suffix = (
        "check duty, slew and pin split"
        if declared is not None
        else "check duty, slew and pin split; override in power-intent.yaml"
    )
    return (
        row,
        "medium" if declared is not None else "low",
        f"{'supply_current field' if declared is not None else reason}; "
        f"DC={current:g} A, step={step:g} A; {suffix}",
    )


def _capacitors(draft, parts, volts):
    started = perf_counter()
    count = 0
    known_rating = known_material = 0
    for part in parts.values():
        if part.kind != "capacitor" and not re.match(r"^C\d", part.ref, re.I):
            continue
        count += 1
        comp = part.placement or Component(part.ref, "", "", 0, 0)
        comp = replace(
            comp,
            attributes={**part.device, **comp.attributes},
            value=comp.value or part.value,
            footprint_name=comp.footprint_name or part.footprint,
        )
        fields = capacitor_fields(comp)
        bias = max((abs(volts.get(net, 0)) for net in nets(part)), default=0)
        spec = fields.model(bias)
        if spec is None:
            draft.record(part.ref, "low", "unresolved value or non-ceramic; no MLCC model")
            continue
        if fields.rated:
            known_rating += 1
        if fields.dielectric != "unknown":
            known_material += 1
        assumed = []
        if fields.dielectric == "unknown":
            assumed.append("dielectric")
        if not fields.rated:
            assumed.append("rating")
        if fields.esr is None:
            assumed.append("ESR")
        if fields.esl is None:
            assumed.append("ESL")
        if spec.get("bias_curve"):
            assumed.append("bias curve")
        draft.models.setdefault("capacitors", {})[part.ref] = spec
        draft.record(
            part.ref,
            "low" if not fields.rated or fields.dielectric == "unknown" else "medium",
            f"MLCC {fields.evidence}; {fields.package}; estimates: {', '.join(assumed) or 'none'}",
        )
    if count:
        _track("mlcc_hydration", started, count)
    return {
        "capacitors_seen": count,
        "capacitors_modeled": len(draft.models.get("capacitors", {})),
        "capacitors_rated": known_rating,
        "capacitors_dielectric_known": known_material,
    }


def _source_candidates(parts, grounds, targets, bridge_nets, driven):
    roots = defaultdict(list)
    for part in parts.values():
        if part.kind != "connector" or not nets(part) & grounds:
            continue
        for net in ordered(nets(part) - grounds - driven):
            if net not in targets and net not in bridge_nets:
                continue
            src = _source(part, net, net in targets)
            if src:
                score, value, confidence, why = src
                domain = sorted(nets(part) & grounds, key=lambda n: (n.upper() != "GND", n))[0]
                roots[net].append((score, part.ref, value, confidence, why, domain))
    return roots


def _series_graph(parts, grounds, excluded, blocked, targets):
    graph = defaultdict(list)
    for part in parts.values():
        if part.ref in excluded or nets(part) & (grounds | blocked):
            continue
        spec = series_model(part)
        if not spec:
            continue
        pair = diode_ends(part)
        a, b = pair or ordered(nets(part))
        graph[a].append((b, part, *spec))
        if not pair:
            graph[b].append((a, part, *spec))
    # Prune dead-end signal jumpers. Only edges from which a real target is reachable survive.
    incoming = defaultdict(set)
    for a, rows in graph.items():
        for b, *_ in rows:
            incoming[b].add(a)
    reachable = set(targets)
    queue = deque(ordered(targets))
    while queue:
        for parent in ordered(incoming[queue.popleft()] - reachable):
            reachable.add(parent)
            queue.append(parent)
    return {
        a: [row for row in rows if row[0] in reachable]
        for a, rows in graph.items()
        if a in reachable
    }


def _estimate_link(draft, part, src, dst, kind, ohm, esl):
    row = dict(refdes=part.ref, input_net=src, output_net=dst, resistance_ohm=ohm, esl_h=esl)
    if kind == "diode":
        row["diode"] = part.ref
        schottky = bool(re.search("SCHOTTKY|肖特基|SS[12345][0-9]|1N58", text(part)))
        draft.models.setdefault("diodes", {})[part.ref] = dict(
            is_a=1e-6 if schottky else 1e-12, n=1.15, rs=0.05, cjo=40e-12
        )
    draft.series_links.append(row)
    basis = "symbol polarity" if diode_ends(part) else "unique powered side"
    draft.record(
        part.ref,
        "medium" if kind == "shunt" else "low",
        f"{src} -> {dst}: {kind}, {basis}; verify series R/L and junction model",
    )


def _register_power_switch(draft, stage, part, volts):
    """Model a current-limit / load switch as a low-Rds_on pass-through link (Vout = Vin)."""
    rds_on = resistance(part.device.get("rds_on", "")) or 0.08
    draft.series_links.append(
        dict(
            refdes=part.ref,
            input_net=stage.src,
            output_net=stage.dst,
            resistance_ohm=rds_on,
            esl_h=1.0e-9,
        )
    )
    vin = volts[stage.src]
    draft.record(
        part.ref,
        "medium",
        f"power_switch: {stage.src} -> {part.ref} -> {stage.dst}; "
        f"pass-through Rds_on={rds_on:g} ohm, Vout=Vin ({vin:g} V)",
    )
    return vin


def _register_stage(draft, stage, part, attached, volts):
    value, confidence, why = output_voltage(part, stage, attached)
    if not value:
        draft.record(part.ref, "low", why)
        return None
    kind = stage.kind
    if (
        kind in {"buck", "ldo"}
        and abs(value) >= abs(volts[stage.src])
        or (kind == "boost" and abs(value) <= abs(volts[stage.src]))
    ):
        draft.record(part.ref, "low", "inconsistent input/output ratio; stage omitted")
        return None
    eta, freq = converter_defaults(part)
    iq = read_amps(part, "quiescent_current")
    row = dict(
        refdes=part.ref,
        input_net=stage.src,
        output_net=stage.dst,
        voltage_v=value,
        input_ground_net=stage.ground_in,
        output_ground_net=stage.ground_out,
        kind="switcher" if kind in {"buck", "boost", "buck_boost"} else kind,
        efficiency_pct=eta
        or {"buck": 90, "boost": 85, "buck_boost": 88, "ldo": 100, "isolated": 80}[kind],
        quiescent_current_a=iq if iq is not None else (50e-6 if kind == "ldo" else 1e-3),
    )
    if stage.terminal != part.ref:
        terminal = next(c for c in attached[stage.dst] if c.ref == stage.terminal)
        row["phases"] = [
            dict(
                refdes=stage.terminal,
                pins=[p.pin_number for p in terminal.pins if p.net == stage.dst],
                resistance_ohm=resistance(terminal.device.get("dcr", "")) or 0.0,
            )
        ]
    draft.regulators.append(row)
    path = f"{stage.src} -> {part.ref}"
    if stage.switch:
        path += f" ({stage.switch}, L={stage.coil}, source={stage.terminal})"
    elif kind in {"buck", "boost", "buck_boost"}:
        path += " (module, no exposed switch copper)"
    eta_note = (
        "current pass-through"
        if kind == "ldo"
        else (f"efficiency={row['efficiency_pct']:g}% ({'field' if eta else 'estimate'})")
    )
    draft.record(
        part.ref,
        confidence,
        f"{kind}: {path} -> {stage.dst}; {why}; {eta_note}; "
        f"Iq={row['quiescent_current_a']:g} A ({'field' if iq is not None else 'estimate'})",
    )
    return value, freq


def infer_power(board, fused):
    """Walk outward from physical inputs, then fold independent loads back exactly once."""
    started = perf_counter()
    draft = Draft()
    parts = physical_parts(board, fused)
    grounds = ground_nets(parts, board)
    draft.ground_nets = list(ordered(grounds))
    attached = defaultdict(list)
    for part in parts.values():
        for net in ordered(nets(part)):
            attached[net].append(part)
    candidates = defaultdict(list)
    for part in parts.values():
        stage = identify_converter(part, attached, grounds)
        if stage:
            candidates[stage.dst].append(stage)
    stages = {net: rows[0] for net, rows in candidates.items() if len(rows) == 1}
    for net, rows in candidates.items():
        if len(rows) > 1:
            draft.record(net, "low", "conflicting converter outputs; review sources")
    switch_nets = {s.switch for rows in candidates.values() for s in rows if s.switch}
    consumed = {
        ref for s in stages.values() for ref in (s.coil, s.rectifier, s.high_side, s.low_side)
    }
    converters = {s.ref for rows in candidates.values() for s in rows}
    entries = {s.src for s in stages.values()}
    # Pin-specific evidence is mandatory for auto-upgrading an otherwise ambiguous PCB.
    named_inputs = {
        p.net
        for part in parts.values()
        if part.kind in {"mcu_soc", "transceiver_ic"} and part.ref not in converters
        for p in part.pins
        if p.net and supply_pin(p)
    }
    targets = (entries | named_inputs) - grounds - switch_nets
    load_candidates = {
        (part.ref, p.net)
        for part in parts.values()
        if part.kind in {"mcu_soc", "transceiver_ic"} and part.ref not in converters
        for p in part.pins
        if p.net in named_inputs - grounds - switch_nets
        and supply_pin(p)
        and p.electrical_type != "power_out"
    }
    graph = _series_graph(parts, grounds, consumed, switch_nets, targets)
    roots = _source_candidates(parts, grounds, targets, set(graph), set(candidates))
    source, volts, domains = {}, {}, {}
    switches = []
    outgoing = defaultdict(list)
    for stage in stages.values():
        outgoing[stage.src].append(stage)
    children = defaultdict(dict)
    # An external port beyond a filter is not another independent supply.
    queue = deque()

    def add(net, terminal, v, domain):
        source[net], volts[net], domains[net] = terminal, v, domain
        queue.append(net)

    for priority, net in sorted((min(rows)[0], net) for net, rows in roots.items()):
        if net in source:
            continue
        options = sorted(roots[net])
        if len(options) > 1 and options[1][0] == priority:
            draft.record(net, "low", "ambiguous external sources; review connector direction")
            continue
        _, ref, v, confidence, why, domain = options[0]
        add(net, ref, v, domain)
        draft.regulators.append(
            dict(
                refdes=ref,
                kind="source",
                output_net=net,
                voltage_v=v,
                output_ground_net=domain,
                input_ground_net=domain,
            )
        )
        draft.record(ref + "." + net, confidence, f"external_source: {why}")
        while queue:
            src = queue.popleft()
            for stage in outgoing[src]:
                if stage.dst in source or stage.ground_in != domains[src]:
                    draft.record(stage.ref, "low", "competing supply or different input ground")
                    continue
                if stage.kind == "power_switch":
                    v = _register_power_switch(draft, stage, parts[stage.ref], volts)
                    add(stage.dst, stage.ref, v, stage.ground_out)
                    children[src][stage.dst] = stage.ref
                    continue
                result = _register_stage(draft, stage, parts[stage.ref], attached, volts)
                if result:
                    v, freq = result
                    add(stage.dst, stage.terminal, v, stage.ground_out)
                    children[src][stage.dst] = stage.ref
                    if stage.switch:
                        switches.append((stage, freq))
            for dst, part, kind, ohm, esl in graph.get(src, ()):
                if dst in source or dst in candidates:
                    continue
                if dst not in targets and not any(
                    other not in source and other != dst for other, *_ in graph.get(dst, ())
                ):
                    continue
                _estimate_link(draft, part, src, dst, kind, ohm, esl)
                add(dst, part.ref, volts[src], domains[src])
                children[src][dst] = part.ref
    for stage in stages.values():
        if stage.src not in source:
            draft.record(
                stage.ref, "low", f"no unambiguous source on {stage.src}; stage unresolved"
            )
    standby = set()
    currents = defaultdict(dict)
    for part in parts.values():
        if part.kind not in {"mcu_soc", "transceiver_ic"} or part.ref in converters:
            continue
        supplies = ordered(
            p.net
            for p in part.pins
            if p.net in source
            and (supply_pin(p) or (not p.pin_name or p.pin_name.isdigit()))
            and domains[p.net] in nets(part)
            and p.electrical_type != "power_out"
        )
        count = sum(not n.upper().endswith("VBAT") for n in supplies)
        index = 0
        for net in supplies:
            backup = net.upper().endswith("VBAT") and len(supplies) > 1
            if backup:
                standby.add(net)
            row, level, note = _load(part, net, domains[net], 1 if backup else max(count, 1), index)
            if not backup:
                index += 1
            draft.loads.append(row)
            draft.record(part.ref + "." + net, level, note)
            currents[net][part.ref] = row["current_a"]
    regs = {r["output_net"]: r for r in draft.regulators}
    for src in reversed(source):
        for dst, ref in children[src].items():
            amps = sum(currents[dst].values())
            if r := regs.get(dst):
                if r["kind"] != "ldo":
                    amps *= abs(volts[dst] / volts[src]) * 100 / r["efficiency_pct"]
                amps += r["quiescent_current_a"]
            currents[src][ref] = currents[src].get(ref, 0) + amps
    for net in source:
        caps = list(
            ordered(
                c.ref
                for c in attached[net]
                if c.kind == "capacitor" and nets(c) == {net, domains[net]}
            )
        )
        optional = list(
            ordered(c.ref for c in attached[net] if c.kind == "connector" and c.ref != source[net])
        )
        draft.rails.append(
            dict(
                net=net,
                nominal_voltage_v=volts[net],
                source_refs=[source[net]],
                load_refs=list(ordered(currents[net])),
                optional_load_refs=optional,
                decoupling_cap_refs=caps,
                return_gnd_net=domains[net],
                voltage_inferred=True,
                role_source="auto_power",
            )
        )
    coverage = _capacitors(draft, parts, volts)
    power_switch_refs = {s.ref for s in stages.values() if s.kind == "power_switch"}
    coverage.update(
        converters_seen=len(
            converters | {p.ref for p in parts.values() if p.kind == "power_converter"}
        ),
        converters_resolved=sum(1 for reg in draft.regulators if reg.get("input_net")),
        sources=sum(1 for reg in draft.regulators if not reg.get("input_net")),
        power_switches=sum(1 for lnk in draft.series_links if lnk["refdes"] in power_switch_refs),
        series_links=len(draft.series_links),
        loads=len(draft.loads),
        load_candidates=len(load_candidates | {(row["refdes"], row["net"]) for row in draft.loads}),
        switchers=sum(reg.get("kind") == "switcher" for reg in draft.regulators),
        hot_branches=0,
        routed_switchers=0,
    )
    if switches:
        _make_switchers(draft, board, parts, volts, currents, switches, coverage)
    if draft.regulators or draft.models or draft.provenance:
        draft.analysis["inference"] = dict(
            method="auto_power_v1",
            coverage=coverage,
            load_flow_a={n: dict(row) for n, row in currents.items() if row},
        )
        primary = sorted(
            draft.loads, key=lambda r: (r["net"] in standby, -r["current_a"], r["refdes"])
        )
        if primary:
            draft.analysis["inference"]["primary_probe"] = [primary[0]["net"], primary[0]["refdes"]]
        _track("power_draft", started, len(parts))
    return draft


def _make_switchers(draft, board, parts, volts, currents, switches, coverage):
    from .commutation import commutation_paths

    started = perf_counter()
    for stage, freq in switches:
        vin, vout = volts[stage.src], volts[stage.dst]
        if min(vin, vout) <= 0:
            draft.record(stage.ref, "low", "signed rails not supported by switching spectrum")
            continue
        coil = parts[stage.coil]
        inductance = reactive(coil.device.get("inductance") or coil.value, inductor=True)
        conf = dict(
            net=stage.switch,
            topology=stage.kind,
            vin_v=vin,
            vout_v=vout,
            inductance_h=inductance or 2.2e-6,
            frequency_hz=freq,
            current_a=sum(currents[stage.dst].values()) or 0.1,
        )
        if board is None or not (
            board.traces_on_net(stage.switch) or any(p.net == stage.switch for p in board.polygons)
        ):
            draft.record(stage.ref, "low", "no routed switch copper; cannot compute coupled noise")
            continue
        loops, summary = commutation_paths(
            board, stage, draft.rails, draft.models.get("capacitors", {})
        )
        conf["hot_loops"] = loops
        if loops:
            coverage["routed_switchers"] += 1
            coverage["hot_branches"] += len({leg["branch"] for leg in loops if leg.get("branch")})
        if coil.placement:
            z = copper_layer_z_mm(board).get(coil.placement.layer, 0.0)
            conf["coil_mm"] = [coil.placement.x_mm, coil.placement.y_mm, z]
        loads = [r for r in draft.loads if r["net"] == stage.dst]
        if len(loads) == 1:
            conf.update(ripple_net=stage.dst, ripple_ref=loads[0]["refdes"])
        draft.record(
            stage.ref,
            "medium" if loops else "low",
            f"{summary}; L={conf['inductance_h']:g} H ({'value' if inductance else 'estimate'}), "
            f"fs={freq:g} Hz; verify L, frequency, transition times and branch weights",
        )
        draft.analysis.setdefault("switchers", []).append(conf)
    _track("hot_loop_trace", started, len(switches))
