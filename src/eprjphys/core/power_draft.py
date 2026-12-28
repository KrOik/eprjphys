"""Evidence-backed, offline v0.2 draft. Data rows are validated by the intent schema."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from decimal import Decimal
from math import isfinite
from time import perf_counter

from .component_catalog import (
    lookup_load_spec,
    lookup_regulator_spec,
    make_provenance,
    match_component_spec,
)
from .ir import Component, copper_layer_z_mm
from .net_classification import (
    guess_voltage_from_net_name,
    is_power_or_supply_net,
    supply_voltage_prior,
)
from .observability import get_active_timing_collector
from .ota_registry import get_ota_compiled, get_ota_domain
from .passive_fields import (
    NON_MLCC_DIELECTRICS,
    capacitor_fields,
    inductor_fields,
    reactive,
    resistance,
)
from .power_components import (
    buck_sense_only,
    converter_catalog_details,
    diode_ends,
    ground_nets,
    identify_converters,
    is_external_power_entry_ref,
    nets,
    normalized,
    output_voltage,
    physical_parts,
    read_amps,
    resistor,
    series_model_with_provenance,
    signed_voltage_from_net_name,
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
    r"RTL8211|RTL8201|LAN8720|YT85[123]1|DP83848|KSZ8081|W5500|JL1111|ETHERNET.*PHY"
)
_AUDIO_RE = re.compile(
    r"ES83(?:88|11)|WM8978|TLV320|MAX98357|HT6872|NS4150|PAM8403|TPA311\d|TPA6120|AK4490|AK4118|PCM2706|ES9023|"
    r"AUDIO.*(?:CODEC|AMP)|音频功放|音频编解码"
)
_MCU_RE = re.compile(
    r"STM32|GD32|CH32|AT32|CW32|R7FA\d|ATMEGA|STC(?:89|15|32)|RP2040|MM32|HC32|APM32|N32G|LPC\d|MSP430|SAMD\d"
)
_USB_HUB_RE = re.compile(
    r"FE1\.1S|FE2\.1|SL2\.1A|GL85[02]|VL81\d|USB251\d|TUSB20\d\d|CH33[45]|USB[-_ ]?HUB|集线器"
)
_USB_UART_RE = re.compile(
    r"CH34[01347]|CP210\d|FT232|FT2232|FT4232|CH9102|PL2303|USB[-_ ]?UART|USB转串口"
)
_FLASH_MEM_RE = re.compile(r"W25Q|GD25Q|MX25L|AT24C|EMMC|SPI[-_ ]?FLASH")
_LOGIC_SENSOR_RE = re.compile(
    r"74LVC|74HC|SN74|SGM3157|GS855[28]|LMV?358|LMV321|LM393|HGV8052|OPA\d|TL07\d|INA[12](?:80|99|26|19|40)|"
    r"SHT[34]\d|MPU6050|MPU6500|ICM[-_ ]?\d|BMP280|BME[26]80|FUSB302|CH224|RS8552|RS6334|TP181"
)
_SMALL_SIGNAL_BJT_RE = re.compile(
    r"(?<![A-Z0-9])(?:SS?8050|SS?8550|2N7002|MMBT\d+|PMBT\d+|BC8[14]7|DTC1\d+|AO340[012]A?|BSS138)(?![A-Z0-9])",
    re.I,
)
_PIN_HEADER_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:HDR|PIN[-_ ]?HEADER|HEADER|1X\d+P|2X\d+P)(?:$|[^A-Z0-9])|排针|排母|方针",
    re.I,
)
_DEBUG_SIGNAL_NET_RE = re.compile(
    r"^(?:SWDIO|SWCLK|SWO|JTAG\w*|TCK|TDI|TDO|TMS|NRST|TXD?\d*|RXD?\d*|SDA\d*|SCL\d*|CAN[HL])$",
    re.I,
)
_DC_POWER_CONN_RE = re.compile(
    r"\bDC[-_ ]?(?:\d+|JACK|IN)|BARREL|电源插座|XT30|XT60|XT90|POWER[-_ ]?IN",
    re.I,
)
_SCREW_TERMINAL_RE = re.compile(
    r"WJ500|KF301|KF128|SCREW[-_ ]?TERM|TERMINAL[-_ ]?BLOCK",
    re.I,
)
_MECH_SWITCH_REF_RE = re.compile(r"^(?:SW|SJ|JP|U_SW)\d*$", re.I)
_MECH_SWITCH_OR_JUMPER_RE = re.compile(
    r"\b(?:SLIDE[-_ ]?SWITCH|TOGGLE[-_ ]?SWITCH|POWER[-_ ]?SWITCH|"
    r"JUMP\w*|SOLDER[-_ ]?JUMP\w*|MK-12\w*|SS-12\w*|SK-12\w*|4VSW)\b",
    re.I,
)
_POWER_ENTRY_PAD_RE = re.compile(
    r"POWER[-_ ]?PAD|PWR[-_ ]?PAD|BAT[-_ ]?PAD|VIN|VBAT|VBUS|XT(?:30|60|90)",
    re.I,
)
_SCHOTTKY_RE = re.compile(
    r"SCHOTTKY|肖特基|\bSS[12345][0-9]\w*|\b1N58\d\d\w*|\bB5819\w*|\bMBR\w*|\bSK[1235]\d\w*|\bSR[1235]\d\w*|\bB[1235][246]0\w*",
    re.I,
)
_STANDARD_BUS_VOLTAGES: tuple[float, ...] = (
    5.0,
    9.0,
    12.0,
    15.0,
    18.0,
    20.0,
    24.0,
    36.0,
    48.0,
)


def _source(part, net, entry):
    """Do not promote an expansion connector on a regulator output to a second driver."""
    pins = {normalized(p) for p in part.pins if p.net == net}
    desc = text(part)
    label = net.upper()
    volts_guess = guess_voltage_from_net_name(net)
    is_pin_header = bool(
        re.match(r"^(?:H|HDR|JP)\d", part.ref, re.I)
        or _PIN_HEADER_RE.search(f"{desc} {part.footprint}")
    ) and not part.ref.upper().startswith("USB")
    is_debug_header = bool(
        not part.ref.upper().startswith("USB")
        and any(_DEBUG_SIGNAL_NET_RE.match(n) for n in nets(part))
    )
    usb = not is_pin_header and (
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
    dc = not is_pin_header and bool(_DC_POWER_CONN_RE.search(f"{desc} {part.footprint}"))
    screw_term = not is_pin_header and bool(_SCREW_TERMINAL_RE.search(f"{desc} {part.footprint}"))
    power_pin = bool(pins & {"VIN", "VCC", "+", "DCIN", "VBAT", "VSYS", "VBUS"})
    volts_field = voltage(part, "output_voltage") or voltage(part, "input_voltage")
    if not (usb or dc or screw_term or power_pin or is_power_or_supply_net(net) or volts_field):
        return None
    kind = (
        "usb_vbus"
        if usb
        else "dc_jack"
        if dc
        else "screw_terminal"
        if screw_term
        else ("entry_connector" if is_external_power_entry_ref(part.ref) else "connector")
    )
    score = (
        0
        if (usb or dc)
        else 1
        if screw_term
        else 3
        if (is_pin_header or is_debug_header)
        else 2
    )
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
    if label.endswith("VBAT") and score == 3:
        return score, 3.0, "low", "optional backup connector, assumed 3 V; check battery"
    if volts:
        return score, volts, "medium", kind + " + supply label"
    if entry and (prior := supply_voltage_prior(net)):
        return score, prior, "low", f"{kind} supply voltage prior, verify operating point"
    neg_rail = bool(label.endswith("-") or label.startswith("-"))
    assumed_v = 12.0 if (dc or screw_term) else 5.0
    if neg_rail:
        assumed_v = -assumed_v
    return score, assumed_v, "low", kind + " assumed voltage; check input"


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
                "usb_hub": (0.075, "USB Hub active prior"),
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
    if _USB_HUB_RE.search(label):
        return ota_priors.get("usb_hub", 0.075), "USB Hub active prior"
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
    fp_text = ((part.placement.footprint_name if part.placement else "") or part.footprint or "")
    if not part.model and re.search(
        r"(?:L|T)QFP[-_]?(?:32|44|48|64|80|100)(?!\d)",
        fp_text,
        re.I,
    ):
        return ota_priors.get("mcu", 0.035), "MCU active prior"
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


_STEADY_LOAD_CATEGORIES: frozenset[str] = frozenset(
    {"analog_adc_dac", "opamp_vref", "sensor", "audio"}
)
_CATEGORY_RAMP_US: dict[str, float] = {
    "mcu_soc": 0.1,
    "fpga": 0.05,
    "memory": 0.08,
    "eth_phy": 0.2,
    "usb_bridge": 0.2,
    "transceiver": 0.2,
    "motor_gate_driver": 0.2,
    "rf_wireless": 1.0,
    "audio": 1.0,
    "analog_adc_dac": 2.0,
    "opamp_vref": 2.0,
    "sensor": 2.0,
}


def _load(part, net, domain, pin_count, index=0):
    """The power-tree load is a DC operating point; the step is incremental, not added twice."""
    backup = net.upper().endswith("VBAT") and part.kind == "mcu_soc"
    ota = get_ota_domain("load_priors")
    default_step_ratio = ota.get("step_ratio", 0.5)
    default_slew_ratio = ota.get("slew_ratio", 10.0)
    declared = None if backup else read_amps(part, "operating_current_a")
    if not backup and declared is None:
        declared = read_amps(part, "supply_current")
    has_part_identity = bool(
        (part.value and part.value.strip())
        or (part.model and part.model.strip())
        or any(
            str(part.device.get(k) or "").strip()
            for k in (
                "Manufacturer Part",
                "MPN",
                "model",
                "Model",
                "part_name",
                "LCSC Part Name",
                "Supplier Part",
            )
        )
    )
    spec = (
        None
        if (backup or not has_part_identity)
        else lookup_load_spec(
            refdes=part.ref,
            value=part.value,
            mpn=part.model,
            name=part.symbol,
            footprint=part.footprint,
            attributes=part.device,
        )
    )
    field_prov: dict[str, dict] = {}
    spec_i_typ: float | None = None
    spec_i_max: float | None = None
    spec_step: float | None = None
    spec_tr_ns: float | None = None
    spec_vtol_pct: float | None = None
    spec_noise_mv: float | None = None

    if spec is not None:
        p = spec.params
        if p.get("i_typ_a") is not None:
            spec_i_typ = float(p["i_typ_a"])
        elif p.get("iq_operating_a") is not None:
            spec_i_typ = float(p["iq_operating_a"])
        if p.get("i_max_a") is not None:
            spec_i_max = float(p["i_max_a"])
        if p.get("step_di_a") is not None:
            spec_step = float(p["step_di_a"])
        if p.get("tr_ns") is not None and float(p["tr_ns"]) > 0:
            spec_tr_ns = float(p["tr_ns"])
        if p.get("vtol_pct") is not None:
            spec_vtol_pct = float(p["vtol_pct"])
        if p.get("noise_sensitivity_mv") is not None:
            spec_noise_mv = float(p["noise_sensitivity_mv"])
        elif spec.category in {"analog_adc_dac", "opamp_vref"}:
            spec_noise_mv = 10.0

    typical, prior_reason = _load_prior(part, net)
    if declared is not None:
        base_current = declared
        current_source = "board_attribute"
        current_conf = "medium"
        current_reason = (
            "operating_current_a field" if part.device.get("operating_current_a")
            else "supply_current field"
        )
    elif spec is not None and spec_i_typ is not None:
        base_current = spec_i_typ
        current_source = "datasheet_catalog"
        current_conf = spec.confidence
        current_reason = f"{spec.canonical_name} ({spec.datasheet_ref}) i_typ={spec_i_typ:g} A"
    else:
        base_current = typical
        current_source = "heuristic_default"
        current_conf = "low"
        current_reason = prior_reason

    current = _split_current(base_current, pin_count, index)
    field_prov["current_a"] = make_provenance(
        current, current_source, current_conf, current_reason
    )
    if spec is not None and spec_i_max is not None:
        i_max_split = _split_current(spec_i_max, pin_count, index)
        field_prov["i_max_a"] = spec.provenance(
            "i_max_a",
            value=i_max_split,
            basis=f"{spec.canonical_name} ({spec.datasheet_ref}): i_max={spec_i_max:g} A",
        )
    if spec is not None and spec_vtol_pct is not None:
        field_prov["vtol_pct"] = spec.provenance(
            "vtol_pct",
            value=spec_vtol_pct,
            basis=f"{spec.canonical_name} ({spec.datasheet_ref}): Vtol=±{spec_vtol_pct:g}%",
        )
    if spec is not None and spec_noise_mv is not None:
        field_prov["noise_sensitivity_mv"] = make_provenance(
            spec_noise_mv,
            "datasheet_catalog" if "noise_sensitivity_mv" in spec.params else "power_tree_derived",
            spec.confidence if "noise_sensitivity_mv" in spec.params else "medium",
            f"{spec.canonical_name} ({spec.datasheet_ref}): "
            f"analog/sensitive noise budget {spec_noise_mv:g} mV",
        )

    declared_step = None if backup else read_amps(part, "load_step")
    if declared_step is not None:
        step = _split_current(declared_step, pin_count, index)
        step_prov = make_provenance(
            step, "board_attribute", "medium", f"load_step field ({step:g} A)"
        )
    elif spec is not None and spec_step is not None:
        step = _split_current(spec_step, pin_count, index)
        step_prov = spec.provenance(
            "step_di_a",
            value=step,
            basis=f"{spec.canonical_name} ({spec.datasheet_ref}): step_di={spec_step:g} A",
        )
    else:
        ratio = (
            0.25
            if (spec is not None and spec.category in _STEADY_LOAD_CATEGORIES)
            else default_step_ratio
        )
        step = float(f"{current * ratio:.15g}")
        step_prov = make_provenance(
            step,
            "power_tree_derived" if spec is not None else "heuristic_default",
            "medium" if spec is not None else "low",
            f"Derived {int(round(ratio * 100))}% load step from {current_reason}",
        )

    row = dict(refdes=part.ref, net=net, current_a=current, ground_net=domain)
    if step:
        if spec is not None and spec_tr_ns is not None:
            slew = max(0.05, min(500.0, step / (spec_tr_ns * 1e-3)))
            slew = float(f"{slew:.15g}")
            slew_prov = make_provenance(
                slew,
                "power_tree_derived",
                spec.confidence,
                f"{spec.canonical_name} ({spec.datasheet_ref}): di/dt from tr={spec_tr_ns:g} ns",
            )
        elif spec is not None and spec.category in _CATEGORY_RAMP_US:
            ramp_us = _CATEGORY_RAMP_US[spec.category]
            slew = float(f"{step / ramp_us:.15g}")
            slew_prov = make_provenance(
                slew,
                "power_tree_derived",
                "medium",
                f"{spec.canonical_name} ({spec.category}): assumed {ramp_us:g} us transient ramp",
            )
        else:
            slew = float(f"{step * default_slew_ratio:.15g}")
            slew_prov = make_provenance(
                slew,
                "heuristic_default",
                "low",
                "Default 0.1 us load step ramp prior",
            )
        row["load_step"] = dict(step_a=step, slew_a_per_us=slew)
        field_prov["step_a"] = step_prov
        field_prov["slew_a_per_us"] = slew_prov
    row["field_provenance"] = field_prov
    suffix = (
        "check duty, slew and pin split"
        if declared is not None or current_source == "datasheet_catalog"
        else "check duty, slew and pin split; override in power-intent.yaml"
    )
    level = (
        "high"
        if current_source == "datasheet_catalog" and current_conf == "high"
        else ("medium" if declared is not None or current_source == "datasheet_catalog" else "low")
    )
    return (
        row,
        level,
        f"{current_reason}; DC={current:g} A, step={step:g} A; {suffix}",
    )


def _capacitors(draft, parts, volts):
    started = perf_counter()
    count = 0
    known_rating = known_material = 0
    cap_provenance: dict[str, dict] = {}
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
        diel_eff = str(spec.get("dielectric", "unknown"))
        is_non_mlcc = diel_eff in NON_MLCC_DIELECTRICS
        src_nom = (
            "datasheet_catalog"
            if fields.evidence in {"mpn", "lcsc", "datasheet_catalog"}
            else "board_attribute"
        )
        cap_prov = {
            "nominal_f": make_provenance(
                spec["nominal_f"],
                src_nom,
                "high" if src_nom == "datasheet_catalog" else "medium",
                f"Capacitor {fields.evidence} ({fields.package})",
            ),
            "dielectric": make_provenance(
                diel_eff,
                src_nom if fields.dielectric != "unknown" else "package_template",
                "high" if fields.dielectric != "unknown" else "low",
                f"{'Non-MLCC bulk' if is_non_mlcc else 'MLCC'} "
                f"dielectric={diel_eff} ({fields.package})",
            ),
            "esr_ohm": make_provenance(
                spec["esr_ohm"],
                "datasheet_catalog"
                if fields.esr is not None and fields.evidence == "datasheet_catalog"
                else ("board_attribute" if fields.esr is not None else "package_template"),
                "high" if fields.esr is not None else "medium",
                f"ESR={spec['esr_ohm'] * 1e3:g} mOhm ({fields.package})",
            ),
            "esl_h": make_provenance(
                spec["esl_h"],
                "board_attribute" if fields.esl is not None else "package_template",
                "high" if fields.esl is not None else "medium",
                f"Body ESL={spec['esl_h'] * 1e9:g} nH ({fields.package})",
            ),
        }
        if spec.get("rated_v") is not None:
            cap_prov["rated_v"] = make_provenance(
                spec["rated_v"],
                src_nom if fields.rated else "heuristic_default",
                "high" if fields.rated else "low",
                f"Rated {spec['rated_v']:g} V "
                f"({'BOM/MPN' if fields.rated else 'assumed from bias'})",
            )
        cap_provenance[part.ref] = cap_prov
        draft.models.setdefault("capacitors", {})[part.ref] = spec
        kind_label = (
            f"Bulk cap ({diel_eff})"
            if diel_eff in {"AL_ELEC", "TANTALUM", "POLYMER", "FILM"}
            else "MLCC"
        )
        draft.record(
            part.ref,
            "low" if not fields.rated or fields.dielectric == "unknown" else "medium",
            f"{kind_label} {fields.evidence}; {fields.package}; "
            f"estimates: {', '.join(assumed) or 'none'}",
        )
    if count:
        _track("mlcc_hydration", started, count)
    return {
        "capacitors_seen": count,
        "capacitors_modeled": len(draft.models.get("capacitors", {})),
        "capacitors_rated": known_rating,
        "capacitors_dielectric_known": known_material,
        "_cap_provenance": cap_provenance,
    }


def _source_candidates(parts, grounds, targets, bridge_nets, driven, entries=()):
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

    # Fallback for 1-pin power solder pads / ungrounded entry headers (e.g. POWER_PAD_FP on VIN)
    # ONLY on converter entry rails that have no grounded 2-pin connector candidate.
    if entries and grounds:
        primary_gnd = next((g for g in ordered(grounds) if g.upper() == "GND"), ordered(grounds)[0])
        for part in parts.values():
            if part.kind not in {"connector", "test_point"}:
                continue
            if nets(part) & grounds:
                continue
            part_nets = ordered(nets(part) - grounds - driven)
            if len(part_nets) != 1:
                continue
            net = part_nets[0]
            if net not in entries or net in roots:
                continue
            desc = f"{text(part)} {part.footprint}"
            if part.kind == "test_point" and not (
                _POWER_ENTRY_PAD_RE.search(desc) or is_external_power_entry_ref(part.ref)
            ):
                continue
            volts_guess = guess_voltage_from_net_name(net)
            volts_field = voltage(part, "output_voltage") or voltage(part, "input_voltage")
            if volts_field:
                v_val, conf, why = volts_field, "high", "single-pin power pad voltage field"
            elif volts_guess:
                v_val, conf, why = volts_guess, "medium", "single-pin power entry + rail label"
            elif prior := supply_voltage_prior(net):
                v_val, conf, why = prior, "low", "single-pin supply voltage prior"
            else:
                neg = bool(net.strip().endswith("-") or net.strip().startswith("-"))
                v_val = -12.0 if neg else 12.0
                conf = "low"
                why = "single-pin power entry assumed voltage; check input"
            roots[net].append((4, part.ref, v_val, conf, why, primary_gnd))
    return roots


def _mechanical_switch_bridges(parts, grounds, excluded, blocked, targets):
    """Detect mechanical power switches / solder jumpers bridging two live supply rails."""
    bridges = defaultdict(list)
    for part in parts.values():
        if part.ref in excluded:
            continue
        desc = f"{text(part)} {part.footprint}"
        if not (
            _MECH_SWITCH_REF_RE.match(part.ref) or _MECH_SWITCH_OR_JUMPER_RE.search(desc)
        ):
            continue
        live = ordered(nets(part) - grounds - blocked)
        if len(live) < 2 or len(live) > 4:
            continue
        ohm = 0.05
        esl = 1.0e-9
        prov = {
            "resistance_ohm": make_provenance(
                ohm,
                "heuristic_default",
                "low",
                f"Mechanical switch/jumper {part.ref} contact resistance (50 mOhm)",
            ),
            "esl_h": make_provenance(
                esl,
                "heuristic_default",
                "low",
                f"Mechanical switch/jumper {part.ref} body ESL (1 nH)",
            ),
        }
        if len(live) == 2:
            a, b = live
            if a not in targets and b not in targets:
                continue
            bridges[a].append((b, part, "switch", ohm, esl, prov))
            bridges[b].append((a, part, "switch", ohm, esl, prov))
            continue
        is_jumper = bool(
            re.match(r"^(?:SJ|JP)\d+", part.ref, re.I) or re.search(r"JUMP|短接", desc, re.I)
        )
        if is_jumper:
            tgt_nets = [n for n in live if n in targets]
            src_nets = [n for n in live if n not in targets]
            for s_n in src_nets or tgt_nets:
                for t_n in tgt_nets:
                    if s_n != t_n:
                        bridges[s_n].append((t_n, part, "switch", 0.005, 0.3e-9, prov))
        elif len(live) == 3:
            # SPDT selector switch: pin '2' is center pole; connect throws -> pole without shorting throws.
            pole = next(
                (p.net for p in part.pins if p.pin_number == "2" and p.net in live),
                next((n for n in live if n in targets), live[1]),
            )
            throws = [n for n in live if n != pole]
            if pole in targets:
                for th in throws:
                    bridges[th].append((pole, part, "switch", ohm, esl, prov))
            else:
                for th in throws:
                    if th in targets:
                        bridges[pole].append((th, part, "switch", ohm, esl, prov))
    return bridges


def _series_graph(parts, grounds, excluded, blocked, targets):
    graph = defaultdict(list)
    for part in parts.values():
        if part.ref in excluded or nets(part) & (grounds | blocked):
            continue
        spec = series_model_with_provenance(part)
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


def _estimate_link(draft, part, src, dst, kind, ohm, esl, field_prov=None):
    row = dict(refdes=part.ref, input_net=src, output_net=dst, resistance_ohm=ohm, esl_h=esl)
    if field_prov:
        row["field_provenance"] = dict(field_prov)
    if kind == "diode":
        row["diode"] = part.ref
        schottky = bool(_SCHOTTKY_RE.search(text(part)))
        draft.models.setdefault("diodes", {})[part.ref] = dict(
            is_a=1e-6 if schottky else 1e-12, n=1.15, rs=0.05, cjo=40e-12
        )
    draft.series_links.append(row)
    basis = "symbol polarity" if diode_ends(part) else "unique powered side"
    r_src = (field_prov or {}).get("resistance_ohm", {}).get("source", "heuristic_default")
    level = (
        "medium"
        if (kind == "shunt" or r_src in {"datasheet_catalog", "board_attribute"})
        else "low"
    )
    draft.record(
        part.ref,
        level,
        f"{src} -> {dst}: {kind}, {basis}; verify series R/L and junction model",
    )


def _register_power_switch(draft, stage, part, volts):
    """Model a current-limit / load switch as a low-Rds_on pass-through link (Vout = Vin)."""
    details = converter_catalog_details(part)
    rds_attr = resistance(part.device.get("rds_on", ""))
    field_prov: dict[str, dict] = {}
    if rds_attr is not None:
        rds_on = rds_attr
        field_prov["resistance_ohm"] = make_provenance(
            rds_on, "board_attribute", "high", f"Board rds_on attribute ({rds_on * 1e3:g} mOhm)"
        )
    elif details.get("rds_on_ohm") is not None:
        rds_on = float(details["rds_on_ohm"])
        field_prov["resistance_ohm"] = details["rds_on_provenance"]
    else:
        rds_on = 0.08
        field_prov["resistance_ohm"] = make_provenance(
            rds_on, "heuristic_default", "low", "Default load-switch Rds(on) (80 mOhm)"
        )
    if details.get("iout_max_a") is not None:
        field_prov["iout_max_a"] = details["iout_max_provenance"]
    draft.series_links.append(
        dict(
            refdes=part.ref,
            input_net=stage.src,
            output_net=stage.dst,
            resistance_ohm=rds_on,
            esl_h=1.0e-9,
            field_provenance=field_prov,
        )
    )
    vin = volts[stage.src]
    draft.record(
        part.ref,
        "high" if field_prov["resistance_ohm"]["source"] == "datasheet_catalog" else "medium",
        f"power_switch: {stage.src} -> {part.ref} -> {stage.dst}; "
        f"pass-through Rds_on={rds_on:g} ohm, Vout=Vin ({vin:g} V)",
    )
    return vin, details.get("iout_max_a"), details.get("iout_max_provenance")


def _derive_loop_bandwidth(kind: str, freq: float, details: dict) -> tuple[float, dict]:
    if details.get("loop_bandwidth_hz") is not None:
        return float(details["loop_bandwidth_hz"]), details["loop_bandwidth_provenance"]
    if kind == "ldo":
        return 30e3, make_provenance(
            30e3, "power_tree_derived", "medium", "Typical LDO unity-gain loop bandwidth (~30 kHz)"
        )
    if kind == "isolated":
        return 10e3, make_provenance(
            10e3,
            "power_tree_derived",
            "low",
            "Typical isolated converter optocoupler loop bandwidth (~10 kHz)",
        )
    if kind in {"boost", "buck_boost"}:
        bw = round(float(freq) / 15.0, 1)
        return bw, make_provenance(
            bw,
            "power_tree_derived",
            "medium",
            f"Derived f_bw = f_sw/15 ({freq / 1e3:g} kHz / 15) for RHP-zero stability",
        )
    bw = round(float(freq) / 10.0, 1)
    return bw, make_provenance(
        bw,
        "power_tree_derived",
        "medium",
        f"Derived f_bw = f_sw/10 ({freq / 1e3:g} kHz / 10) for buck converter",
    )


def _reconcile_assumed_root_voltage(
    draft, src_net, target_vout, stage_kind, details, volts, volts_conf
) -> bool:
    """When a low-confidence assumed root Vin is below a verified buck/LDO Vout, raise root Vin."""
    if volts_conf.get(src_net) != "low":
        return False
    root_reg = next(
        (r for r in draft.regulators if r.get("kind") == "source" and r["output_net"] == src_net),
        None,
    )
    if root_reg is None:
        return False
    sign = -1.0 if target_vout < 0 else 1.0
    headroom = float(details.get("dropout_v") or 1.5) if stage_kind == "ldo" else 2.0
    min_needed = abs(target_vout) + headroom
    vin_range = details.get("input_range_v")
    max_allowed = float("inf")
    if isinstance(vin_range, list) and len(vin_range) == 2:
        max_allowed = max(abs(vin_range[0]), abs(vin_range[1]))
    chosen = next(
        (v for v in _STANDARD_BUS_VOLTAGES if min_needed <= v <= max_allowed),
        None,
    )
    if chosen is None:
        chosen = min(max_allowed, round(min_needed + 2.0, 1))
    if chosen <= abs(target_vout):
        return False
    new_vin = sign * chosen
    volts[src_net] = new_vin
    root_reg["voltage_v"] = new_vin
    root_prov = root_reg.setdefault("field_provenance", {})
    root_prov["voltage_v"] = make_provenance(
        new_vin,
        "power_tree_derived",
        "low",
        f"Raised assumed root input to {new_vin:g} V from downstream "
        f"{stage_kind} Vout={target_vout:g} V; verify input",
    )
    draft.record(
        f"{root_reg['refdes']}.{src_net}",
        "low",
        f"reconciled assumed root Vin -> {new_vin:g} V from "
        f"downstream {stage_kind} Vout={target_vout:g} V",
    )
    return True


def _stage_voltage_provenance(value, confidence, why):
    if why.startswith("Supply voltage prior"):
        origin = "heuristic_default"
    elif "output_voltage field" in why:
        origin = "board_attribute"
    elif "FB:" in why:
        origin = "schematic_divider"
    elif "fixed Vout" in why:
        origin = "datasheet_catalog"
    else:
        origin = "power_tree_derived"
    return make_provenance(value, origin, confidence, why)


def _register_stage(draft, stage, part, attached, volts, volts_conf, phase_refs=()):
    value, confidence, why = output_voltage(part, stage, attached)
    if not value:
        draft.record(part.ref, "low", why)
        return None
    kind = stage.kind
    details = converter_catalog_details(part)
    spec = details.get("spec")

    vin_src = volts[stage.src]
    # Reconcile assumed low-confidence root connector voltage if a verified downstream buck/LDO
    # requires a higher bus voltage (e.g. XT60 VIN assumed 12V feeding a verified 15V buck).
    if (
        kind in {"buck", "ldo"}
        and abs(value) >= abs(vin_src)
        and confidence in {"high", "medium"}
        and _reconcile_assumed_root_voltage(
            draft, stage.src, value, kind, details, volts, volts_conf
        )
    ):
        vin_src = volts[stage.src]

    if (
        (kind in {"buck", "ldo"} and (abs(value) >= abs(vin_src) or vin_src * value < 0))
        or (kind == "boost" and (abs(value) <= abs(vin_src) or vin_src * value < 0))
    ):
        draft.record(part.ref, "low", "inconsistent input/output ratio; stage omitted")
        return None

    eta = details.get("efficiency_pct")
    freq = details["fsw_hz"]
    iq_attr = read_amps(part, "quiescent_current")
    if iq_attr is not None:
        iq_val = iq_attr
        iq_prov = make_provenance(
            iq_val, "board_attribute", "high", f"Board quiescent_current field ({iq_val:g} A)"
        )
    elif details.get("quiescent_current_a") is not None:
        iq_val = float(details["quiescent_current_a"])
        iq_prov = details["iq_provenance"]
    else:
        iq_val = 50e-6 if kind == "ldo" else 1e-3
        iq_prov = make_provenance(
            iq_val,
            "heuristic_default",
            "low",
            f"Default {kind} quiescent current ({iq_val * 1e6:g} uA)",
        )

    reg_kind = "switcher" if kind in {"buck", "boost", "buck_boost"} else kind
    default_eta = {"buck": 90, "boost": 85, "buck_boost": 88, "ldo": 100, "isolated": 80}[kind]
    eff_val = float(eta) if eta is not None else float(default_eta)
    eff_prov = details.get("efficiency_provenance") or make_provenance(
        eff_val,
        "power_tree_derived" if kind == "ldo" else "heuristic_default",
        "high" if kind == "ldo" else "low",
        "LDO current pass-through (Iin = Iout + Iq)"
        if kind == "ldo"
        else f"Default {kind} efficiency estimate ({eff_val:g}%)",
    )
    loop_bw_hz, bw_prov = _derive_loop_bandwidth(kind, freq, details)

    field_prov: dict[str, dict] = {
        "kind": make_provenance(
            reg_kind,
            "datasheet_catalog" if spec is not None else "power_tree_derived",
            spec.confidence if spec is not None else "medium",
            f"{spec.canonical_name} ({spec.datasheet_ref}): topology={spec.topology}"
            if spec is not None
            else f"Inferred {kind} topology from pin/inductor graph",
        ),
        "voltage_v": _stage_voltage_provenance(value, confidence, why),
        "efficiency_pct": eff_prov,
        "quiescent_current_a": iq_prov,
        "loop_bandwidth_hz": bw_prov,
    }

    row: dict = dict(
        refdes=part.ref,
        input_net=stage.src,
        output_net=stage.dst,
        voltage_v=value,
        input_ground_net=stage.ground_in,
        output_ground_net=stage.ground_out,
        kind=reg_kind,
        efficiency_pct=eff_val,
        quiescent_current_a=iq_val,
        loop_bandwidth_hz=loop_bw_hz,
    )
    if kind == "ldo" and details.get("dropout_v") is not None:
        row["dropout_v"] = float(details["dropout_v"])
        field_prov["dropout_v"] = details["dropout_provenance"]
    if details.get("input_range_v") is not None:
        row["input_range_v"] = list(details["input_range_v"])
        field_prov["input_range_v"] = details["input_range_provenance"]
    if details.get("dc_accuracy_pct_or_v") is not None:
        row["dc_accuracy_pct_or_v"] = details["dc_accuracy_pct_or_v"]
        field_prov["dc_accuracy_pct_or_v"] = details["dc_accuracy_provenance"]
    if details.get("iout_max_a") is not None:
        row["iout_max_a"] = float(details["iout_max_a"])
        field_prov["iout_max_a"] = details["iout_max_provenance"]
    row["field_provenance"] = field_prov

    for ref in phase_refs or (stage.terminal,):
        if ref == part.ref:
            continue
        terminal = next(c for c in attached[stage.dst] if c.ref == ref)
        dcr_val = resistance(terminal.device.get("dcr", ""))
        if dcr_val is None and terminal.kind == "inductor_bead":
            comp_t = terminal.placement or Component(terminal.ref, "", "", 0.0, 0.0)
            comp_t = replace(
                comp_t,
                value=comp_t.value or terminal.value,
                footprint_name=comp_t.footprint_name or terminal.footprint,
                attributes={**terminal.device, **comp_t.attributes},
            )
            ind_spec = inductor_fields(comp_t)
            if ind_spec is not None and ind_spec.dcr_ohm is not None:
                dcr_val = ind_spec.dcr_ohm
        row.setdefault("phases", []).append(
            dict(
                refdes=ref,
                pins=[p.pin_number for p in terminal.pins if p.net == stage.dst],
                resistance_ohm=dcr_val or 0.0,
            )
        )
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
    iq_tag = (
        "field"
        if iq_attr is not None
        else ("catalog" if details.get("quiescent_current_a") is not None else "estimate")
    )
    draft.record(
        part.ref,
        confidence,
        f"{kind}: {path} -> {stage.dst}; {why}; {eta_note}; "
        f"Iq={row['quiescent_current_a']:g} A ({iq_tag})",
    )
    return (
        value,
        freq,
        confidence,
        why,
        details.get("iout_max_a"),
        details.get("iout_max_provenance"),
    )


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
        for stage in identify_converters(part, attached, grounds):
            candidates[stage.dst].append(stage)
    stages = {}
    buck_phases = {}
    mux_stages: list = []
    for net, rows in candidates.items():
        same_input = len({(s.ref, s.src) for s in rows}) == 1
        if same_input and all(s.kind == "buck" and s.coil for s in rows):
            # One converter and one reflected load, even for a multiphase rail.
            buck_phases[net] = ordered(s.coil for s in rows)
            stages[net] = rows[0]
        elif len(rows) == 1:
            stages[net] = rows[0]
        elif all(s.kind == "power_switch" for s in rows):
            # OR-ed load switches / dual-input power muxes feeding a common rail.
            stages[net] = rows[0]
            mux_stages.extend(rows[1:])
        else:
            draft.record(net, "low", "conflicting converter outputs; review sources")
    all_active_stages = [*stages.values(), *mux_stages]
    switch_nets = {s.switch for rows in candidates.values() for s in rows if s.switch}
    consumed = {
        ref for s in all_active_stages for ref in (s.coil, s.rectifier, s.high_side, s.low_side)
    }
    consumed.update(ref for phases in buck_phases.values() for ref in phases)
    converters = {s.ref for rows in candidates.values() for s in rows}
    entries = {s.src for s in all_active_stages}

    def _unnamed_pcb_ic(part) -> bool:
        return (
            bool(part.pins)
            and len(part.pins) >= 8
            and bool(nets(part) & grounds)
            and all(not p.pin_name or p.pin_name.isdigit() for p in part.pins)
        )

    # Pin-specific evidence is mandatory for auto-upgrading an otherwise ambiguous PCB;
    # on schematic-less PCB exports where all IC pins are unnamed digits, power-rail pads on
    # multi-pin grounded ICs serve as candidate supply inputs.
    named_inputs = {
        p.net
        for part in parts.values()
        if part.kind in {"mcu_soc", "transceiver_ic"} and part.ref not in converters
        for p in part.pins
        if p.net
        and (
            supply_pin(p)
            or (_unnamed_pcb_ic(part) and is_power_or_supply_net(p.net))
        )
    }
    targets = (entries | named_inputs) - grounds - switch_nets
    load_candidates = {
        (part.ref, p.net)
        for part in parts.values()
        if part.kind in {"mcu_soc", "transceiver_ic"} and part.ref not in converters
        for p in part.pins
        if p.net in named_inputs - grounds - switch_nets
        and (
            supply_pin(p)
            or (_unnamed_pcb_ic(part) and is_power_or_supply_net(p.net))
        )
        and p.electrical_type != "power_out"
    }
    graph = _series_graph(parts, grounds, consumed, switch_nets, targets)
    mech_bridges = _mechanical_switch_bridges(parts, grounds, consumed, switch_nets, targets)
    for src_n, edges in mech_bridges.items():
        graph.setdefault(src_n, []).extend(edges)
    roots = _source_candidates(parts, grounds, targets, set(graph), set(candidates), entries)
    source, volts, domains = {}, {}, {}
    volts_conf: dict[str, str] = {}
    voltage_prov: dict[str, dict] = {}
    supply_limits: dict[str, float] = {}
    supply_limit_prov: dict[str, dict] = {}
    switches = []
    outgoing = defaultdict(list)
    for stage in all_active_stages:
        outgoing[stage.src].append(stage)
    children = defaultdict(dict)
    # An external port beyond a filter is not another independent supply.
    queue = deque()

    def add(net, terminal, v, domain, conf="medium", v_prov=None):
        source[net], volts[net], domains[net] = terminal, v, domain
        volts_conf[net] = conf
        if v_prov is not None:
            voltage_prov[net] = v_prov
        queue.append(net)

    for priority, net in sorted((min(rows)[0], net) for net, rows in roots.items()):
        if net in source:
            continue
        options = sorted(roots[net])
        if len(options) > 1 and options[1][0] == priority:
            tied = [opt for opt in options if opt[0] == priority]
            is_dedicated_vin = bool(re.match(r"^[+-]?VIN\b|_VIN$", net, re.I)) and not any(
                opt[1].upper().startswith("USB") for opt in tied
            )
            if not is_dedicated_vin:
                draft.record(net, "low", "ambiguous external sources; review connector direction")
                continue
        _, ref, v, confidence, why, domain = options[0]
        src_v_source = (
            "board_attribute"
            if "voltage field" in why
            else ("power_tree_derived" if confidence == "medium" else "heuristic_default")
        )
        root_v_prov = make_provenance(v, src_v_source, confidence, f"{ref}: {why}")
        add(net, ref, v, domain, confidence, root_v_prov)
        draft.regulators.append(
            dict(
                refdes=ref,
                kind="source",
                output_net=net,
                voltage_v=v,
                output_ground_net=domain,
                input_ground_net=domain,
                field_provenance={"voltage_v": root_v_prov},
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
                    v, sw_imax, sw_imax_prov = _register_power_switch(
                        draft, stage, parts[stage.ref], volts
                    )
                    sw_v_prov = make_provenance(
                        v,
                        "power_tree_derived",
                        volts_conf.get(src, "medium"),
                        f"Pass-through via power switch {stage.ref} from {src}",
                    )
                    add(
                        stage.dst,
                        stage.ref,
                        v,
                        stage.ground_out,
                        volts_conf.get(src, "medium"),
                        sw_v_prov,
                    )
                    if sw_imax is not None:
                        supply_limits[stage.dst] = float(sw_imax)
                        if sw_imax_prov:
                            supply_limit_prov[stage.dst] = sw_imax_prov
                    children[src][stage.dst] = stage.ref
                    continue
                result = _register_stage(
                    draft,
                    stage,
                    parts[stage.ref],
                    attached,
                    volts,
                    volts_conf,
                    buck_phases.get(stage.dst, ()),
                )
                if result:
                    v, freq, st_conf, st_why, reg_imax, reg_imax_prov = result
                    st_v_prov = draft.regulators[-1].get("field_provenance", {}).get("voltage_v")
                    # Keep root voltage provenance updated if _register_stage reconciled root Vin.
                    if src in voltage_prov and volts[src] != voltage_prov[src]["value"]:
                        root_r = next(
                            (
                                r
                                for r in draft.regulators
                                if r.get("kind") == "source" and r["output_net"] == src
                            ),
                            None,
                        )
                        if root_r and "voltage_v" in root_r.get("field_provenance", {}):
                            voltage_prov[src] = root_r["field_provenance"]["voltage_v"]
                    add(stage.dst, stage.terminal, v, stage.ground_out, st_conf, st_v_prov)
                    if reg_imax is not None:
                        supply_limits[stage.dst] = float(reg_imax)
                        if reg_imax_prov:
                            supply_limit_prov[stage.dst] = reg_imax_prov
                    children[src][stage.dst] = stage.ref
                    if stage.switch:
                        phases = candidates[stage.dst]
                        switches.extend((s, freq, len(phases)) for s in phases)
            for dst, part, kind, ohm, esl, link_prov in graph.get(src, ()):
                if dst in source or dst in candidates:
                    continue
                if dst not in targets and not any(
                    other not in source and other != dst for other, *_ in graph.get(dst, ())
                ):
                    continue
                dst_v_hint = signed_voltage_from_net_name(dst, set(attached.keys()))
                src_v_cur = volts[src]
                if dst_v_hint is not None and (
                    dst_v_hint * src_v_cur < 0.0
                    or abs(dst_v_hint - src_v_cur)
                    > max(1.8, 0.35 * max(abs(dst_v_hint), abs(src_v_cur)))
                ):
                    # Never let a passive inductor/diode path across an unrecognized boost or
                    # inverting converter overwrite an explicitly labelled higher/negative rail.
                    continue
                _estimate_link(draft, part, src, dst, kind, ohm, esl, link_prov)
                link_v_prov = make_provenance(
                    volts[src],
                    "power_tree_derived",
                    volts_conf.get(src, "medium"),
                    f"Series link {part.ref} ({kind}) from {src}",
                )
                add(
                    dst,
                    part.ref,
                    volts[src],
                    domains[src],
                    volts_conf.get(src, "medium"),
                    link_v_prov,
                )
                children[src][dst] = part.ref
    local_bucks = {}
    for stage in stages.values():
        if stage.src not in source:
            draft.record(
                stage.ref, "low", f"no unambiguous source on {stage.src}; stage unresolved"
            )
        # A missing upstream connector or setpoint does not invalidate SW -> L -> rail.
        # Retain the physical boundary without inventing a complete upstream power flow.
        if stage.dst in buck_phases and stage.dst not in source:
            net = stage.dst
            local_bucks[net] = stage.terminal
            domains[net] = stage.ground_out
            value, confidence, why = output_voltage(parts[stage.ref], stage, attached)
            if value:
                volts[net] = value
                voltage_prov[net] = _stage_voltage_provenance(value, confidence, why)
            draft.record(
                net, "medium", f"{stage.ref} via {', '.join(buck_phases[net])}, local output only"
            )
    standby = set()
    currents = defaultdict(dict)
    load_provenance: dict[str, dict] = {}
    load_limits_by_net: dict[str, dict[str, float]] = defaultdict(dict)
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
        if len(supplies) > 1 and _unnamed_pcb_ic(part):
            pin_counts = Counter(p.net for p in part.pins if p.net in supplies)
            multi_pin_rails = [n for n in supplies if pin_counts[n] >= 2]
            if multi_pin_rails:
                min_multi_v = min(abs(volts.get(n, 0.0)) for n in multi_pin_rails)
                supplies = tuple(
                    n
                    for n in supplies
                    if pin_counts[n] >= 2 or abs(volts.get(n, 0.0)) <= min_multi_v + 0.2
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
            fp = row.get("field_provenance")
            if fp:
                load_provenance[f"{part.ref}.{net}"] = fp
                if "i_max_a" in fp and fp["i_max_a"].get("value"):
                    load_limits_by_net[net][part.ref] = float(fp["i_max_a"]["value"])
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
            elif parts[ref].kind == "inductor_bead" and len(currents[dst]) == 1:
                # A filter feeding another bank of the same package is a series
                # link. Attribute that branch to the one load already on this rail.
                load = next(iter(currents[dst]))
                if load in currents[src] and parts[load].kind in {"mcu_soc", "transceiver_ic"}:
                    ref = load
            currents[src][ref] = currents[src].get(ref, 0) + amps

    suggested_currents: dict[str, float] = {}
    current_prov: dict[str, dict] = {}
    for net, terminal in (source | local_bucks).items():
        caps = list(
            ordered(
                c.ref
                for c in attached[net]
                if c.kind == "capacitor" and nets(c) == {net, domains[net]}
            )
        )
        optional = list(
            ordered(c.ref for c in attached[net] if c.kind == "connector" and c.ref != terminal)
        )
        total_i = round(float(sum(currents[net].values())), 6)
        rail_prov: dict[str, dict] = {}
        if net in voltage_prov:
            rail_prov["nominal_voltage_v"] = voltage_prov[net]
        if total_i > 0:
            suggested_currents[net] = total_i
            net_load_sources = [
                load_provenance.get(f"{ref}.{net}", {}).get("current_a", {}).get("source")
                for ref in currents[net]
            ]
            has_catalog = any(
                s in {"datasheet_catalog", "board_attribute"} for s in net_load_sources
            )
            cur_p = make_provenance(
                total_i,
                "datasheet_catalog" if has_catalog else "power_tree_derived",
                "medium" if has_catalog else "low",
                f"Sum of {len(currents[net])} downstream load/stage flow(s) "
                f"on {net} ({total_i:g} A)",
            )
            current_prov[net] = cur_p
            rail_prov["suggested_current_a"] = cur_p
        loads = set(currents[net])
        if net in local_bucks:
            loads.update(c.ref for c in attached[net] if (c.ref, net) in load_candidates)
        if net in buck_phases:
            loads.update(s.ref for s in outgoing[net] if s.ref != stages[net].ref)
            loads.discard(stages[net].ref)
        rail_row = dict(
            net=net,
            nominal_voltage_v=volts.get(net),
            source_refs=list(buck_phases.get(net, (terminal,))),
            load_refs=list(ordered(loads)),
            optional_load_refs=optional,
            decoupling_cap_refs=caps,
            return_gnd_net=domains[net],
            voltage_inferred=net in volts,
            role_source="auto_power",
        )
        if total_i > 0:
            rail_row["suggested_current_a"] = total_i
        if net in supply_limits:
            rail_row["supply_limit_a"] = supply_limits[net]
            if net in supply_limit_prov:
                rail_prov["supply_limit_a"] = supply_limit_prov[net]
        if load_limits_by_net.get(net):
            rail_row["load_limits_a"] = dict(load_limits_by_net[net])
        if rail_prov:
            rail_row["field_provenance"] = rail_prov
        draft.rails.append(rail_row)
    coverage = _capacitors(draft, parts, volts)
    coverage.pop("_cap_provenance", None)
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
    device_diss_w, device_basis = _compute_device_dissipations(draft, source, volts, currents)
    if draft.regulators or draft.models or draft.provenance:
        draft.analysis["inference"] = dict(
            method="auto_power_v1",
            coverage=coverage,
            sense_refs={
                n: [stages[n].ref]
                for n in buck_phases
                if buck_sense_only(parts[stages[n].ref], n)
            },
            load_flow_a={n: dict(row) for n, row in currents.items() if row},
            suggested_current_a=suggested_currents,
            supply_limit_a=supply_limits,
            voltage_provenance=voltage_prov,
            current_provenance=current_prov,
            load_provenance=load_provenance,
            device_dissipation_w=device_diss_w,
            device_power_basis=device_basis,
        )
        primary = sorted(
            draft.loads, key=lambda r: (r["net"] in standby, -r["current_a"], r["refdes"])
        )
        if primary:
            draft.analysis["inference"]["primary_probe"] = [primary[0]["net"], primary[0]["refdes"]]
        _track("power_draft", started, len(parts))
    return draft


def _compute_device_dissipations(draft, source_order, volts, currents):
    """Compute energy-conserving self-dissipation (W) for each active/series device in the tree.

    - LDO self-dissipation: `max(0, Vin_eff - Vout) * Iout + Vin_eff * Iq` (never `Vout * Iout`).
    - Switcher / isolated loss: `Pout * (1/eta - 1) + Vin_eff * Iq`, partitioning known external
      phase-inductor `I^2 * R_dcr` out of the converter IC so total stage loss is never counted twice.
    - Series diode / resistive link: `Vf(I) * I` or `I^2 * R`, propagating `Vin_eff = Vin - Vdrop`
      downstream so `sum(P_devices) == sum(P_sources)` without double-counting link drops.
    - Load IC dissipation: `sum(|Vrail_eff| * I_load)` across powered supply rails.
    """
    import math as _math

    eff_volts = {net: abs(float(v)) for net, v in volts.items()}
    regs_by_dst = {r["output_net"]: r for r in draft.regulators if r.get("input_net")}
    diodes = draft.models.get("diodes", {})
    diss: dict[str, float] = defaultdict(float)
    basis: dict[str, str] = {}
    # A source pin or intermediate terminal can also occur in a flattened
    # list of sinks. The corresponding V*I is throughput, not package heat.
    phase_refs = {
        p["refdes"] for r in draft.regulators for p in (r.get("phases") or ())
    }
    links_by_edge = {
        (lnk["input_net"], lnk["output_net"]): lnk for lnk in draft.series_links
        if lnk["refdes"] not in phase_refs
    }
    stage_refs = {x["refdes"] for x in (*draft.regulators, *links_by_edge.values())}

    for net in source_order:
        if r := regs_by_dst.get(net):
            eff_volts[net] = abs(float(r["voltage_v"]))
            continue
        for (src, dst), lnk in links_by_edge.items():
            if dst != net or src not in eff_volts:
                continue
            i_link = float(sum(currents[dst].values()))
            if i_link <= 0.0:
                eff_volts[dst] = eff_volts[src]
                continue
            if lnk.get("diode"):
                dmod = diodes.get(lnk["diode"], {})
                is_a = max(float(dmod.get("is_a", 1e-6)), 1e-18)
                n_id = float(dmod.get("n", 1.15))
                rs = max(float(dmod.get("rs", 0.05)), 0.0)
                v_drop = min(
                    eff_volts[src],
                    n_id * 0.02585 * _math.log1p(i_link / is_a) + i_link * rs,
                )
                p_lnk = v_drop * i_link
                basis[lnk["refdes"]] = f"diode_conduction: Vf({v_drop:.3f}V)*I({i_link:.4g}A)"
            else:
                r_ohm = max(float(lnk.get("resistance_ohm", 0.0)), 0.0)
                v_drop = min(eff_volts[src], i_link * r_ohm)
                p_lnk = v_drop * i_link
                basis[lnk["refdes"]] = f"series_joule: I({i_link:.4g}A)^2*R({r_ohm:g}ohm)"
            eff_volts[dst] = max(0.0, eff_volts[src] - v_drop)
            if p_lnk > 0.0:
                diss[lnk["refdes"]] += p_lnk

    for reg in draft.regulators:
        src = reg.get("input_net")
        if not src:
            continue
        dst = reg["output_net"]
        ref = reg["refdes"]
        vin = eff_volts.get(src, abs(float(volts.get(src, 0.0))))
        vout = abs(float(reg["voltage_v"]))
        i_out = float(sum(currents[dst].values()))
        iq = max(float(reg.get("quiescent_current_a", 0.0)), 0.0)
        kind = reg.get("kind", "ldo")
        if kind == "ldo":
            p_reg = max(0.0, vin - vout) * i_out + vin * iq
            basis[ref] = (
                f"ldo_loss: ({vin:.3g}V-{vout:.3g}V)*{i_out:.4g}A + {vin:.3g}V*{iq:.3g}A"
            )
            if p_reg > 0.0:
                diss[ref] += p_reg
        else:
            eta = max(0.05, min(1.0, float(reg.get("efficiency_pct", 90.0)) / 100.0))
            p_out = vout * i_out
            p_stage_loss = p_out * (1.0 / eta - 1.0) + vin * iq
            phases = reg.get("phases") or ()
            coils = []
            n_ph = max(len(phases), 1)
            for ph in phases:
                r_dcr = max(float(ph.get("resistance_ohm", 0.0)), 0.0)
                if r_dcr > 0.0 and i_out > 0.0:
                    i_ph = (
                        (p_out / max(eta * vin, 1e-6)) / n_ph
                        if vout > vin > 0.0
                        else i_out / n_ph
                    )
                    p_c = (i_ph * i_ph) * r_dcr
                    coils.append((ph["refdes"], p_c, i_ph, r_dcr))
            # An inconsistent DCR must not create more heat than the entire
            # conversion loss. Keep the efficiency-derived stage total unsplit
            # and leave its attribution explicit in that case.
            p_coils = sum(power for _, power, _, _ in coils)
            coil_refs = {c[0] for c in coils}
            if (
                p_coils > p_stage_loss - vin * iq + 1e-12
                or len(coil_refs) != len(coils)
                or coil_refs & stage_refs
            ):
                p_coils = 0.0
                partition = " (stage total; inconsistent or overlapping phase data)"
            else:
                for coil_ref, p_c, i_ph, r_dcr in coils:
                    diss[coil_ref] += p_c
                    basis[coil_ref] = f"inductor_dcr: I({i_ph:.4g}A)^2*R({r_dcr:g}ohm)"
                partition = f" - Pcoil({p_coils:.4g}W)" if p_coils > 0 else " (stage total)"
            p_ic = max(0.0, p_stage_loss - p_coils)
            basis[ref] = (
                f"{kind}_loss: Pout({p_out:.4g}W)*(1/{eta:.3g}-1) + {vin:.3g}V*{iq:.3g}A"
                + partition
            )
            if p_ic > 0.0:
                diss[ref] += p_ic

    load_rails_by_ref: dict[str, list[str]] = defaultdict(list)
    for row in draft.loads:
        ref = row["refdes"]
        if ref in stage_refs or ref in phase_refs:
            continue
        net = row["net"]
        i_load = max(float(row.get("current_a", 0.0)), 0.0)
        v_rail = eff_volts.get(net, abs(float(volts.get(net, 0.0))))
        p_load = v_rail * i_load
        if p_load > 0.0:
            diss[ref] += p_load
            load_rails_by_ref[ref].append(f"{v_rail:.3g}V*{i_load:.4g}A")
    for ref, terms in load_rails_by_ref.items():
        basis[ref] = "load_power: " + " + ".join(terms)

    cleaned = {
        ref: round(float(val), 6)
        for ref, val in sorted(diss.items())
        if _math.isfinite(val) and val >= 1.0e-6
    }
    cleaned_basis = {ref: basis[ref] for ref in cleaned if ref in basis}
    return cleaned, cleaned_basis


def _make_switchers(draft, board, parts, volts, currents, switches, coverage):
    from .commutation import commutation_paths

    started = perf_counter()
    for stage, freq, phase_count in switches:
        vin, vout = volts[stage.src], volts[stage.dst]
        if min(vin, vout) <= 0:
            draft.record(stage.ref, "low", "signed rails not supported by switching spectrum")
            continue
        part = parts[stage.ref]
        details = converter_catalog_details(part)
        coil = parts[stage.coil]
        coil_comp = coil.placement or Component(coil.ref, "", "", 0.0, 0.0)
        coil_comp = replace(
            coil_comp,
            value=coil_comp.value or coil.value,
            footprint_name=coil_comp.footprint_name or coil.footprint,
            attributes={**coil.device, **coil_comp.attributes},
        )
        ind_spec = inductor_fields(coil_comp)
        inductance_raw = reactive(coil.device.get("inductance") or coil.value, inductor=True)
        if inductance_raw is not None:
            ind_h = inductance_raw
            ind_prov = make_provenance(
                ind_h, "board_attribute", "high", f"{coil.ref}: parsed value {ind_h * 1e6:g} uH"
            )
        elif ind_spec is not None and ind_spec.inductance_h is not None:
            ind_h = ind_spec.inductance_h
            ind_prov = make_provenance(
                ind_h, ind_spec.source, ind_spec.confidence, f"{coil.ref}: {ind_spec.basis}"
            )
        else:
            ind_h = 2.2e-6
            ind_prov = make_provenance(
                ind_h, "heuristic_default", "low", f"{coil.ref}: default 2.2 uH estimate"
            )

        # Switching rise/fall edges: datasheet tr_ns if present, else frequency-class physics prior.
        if details.get("tr_ns") is not None:
            rise_ns = float(details["tr_ns"])
            fall_ns = round(rise_ns * 1.3, 2)
            rise_prov = details["tr_provenance"]
            fall_prov = make_provenance(
                fall_ns,
                "power_tree_derived",
                details["tr_provenance"]["confidence"],
                f"Derived fall_ns ≈ 1.3 * tr_ns ({rise_ns:g} ns)",
            )
        elif freq >= 1.5e6:
            rise_ns, fall_ns = 3.0, 4.0
            rise_prov = make_provenance(
                rise_ns,
                "power_tree_derived",
                "medium",
                f"High-frequency integrated switcher ({freq / 1e3:g} kHz >= 1.5 MHz): ~3 ns rise",
            )
            fall_prov = make_provenance(
                fall_ns,
                "power_tree_derived",
                "medium",
                f"High-frequency integrated switcher ({freq / 1e3:g} kHz >= 1.5 MHz): ~4 ns fall",
            )
        elif freq >= 450e3:
            rise_ns, fall_ns = 5.0, 7.0
            rise_prov = make_provenance(
                rise_ns,
                "power_tree_derived",
                "medium",
                f"Mid-frequency switcher ({freq / 1e3:g} kHz): ~5 ns rise",
            )
            fall_prov = make_provenance(
                fall_ns,
                "power_tree_derived",
                "medium",
                f"Mid-frequency switcher ({freq / 1e3:g} kHz): ~7 ns fall",
            )
        else:
            rise_ns, fall_ns = 12.0, 15.0
            rise_prov = make_provenance(
                rise_ns,
                "power_tree_derived",
                "medium",
                f"Low-frequency / async switcher ({freq / 1e3:g} kHz < 450 kHz): ~12 ns rise",
            )
            fall_prov = make_provenance(
                fall_ns,
                "power_tree_derived",
                "medium",
                f"Low-frequency / async switcher ({freq / 1e3:g} kHz < 450 kHz): ~15 ns fall",
            )

        dead_ns = 5.0
        dead_prov = make_provenance(
            dead_ns, "heuristic_default", "low", "Conservative dead-time estimate (5 ns)"
        )
        qrr_nc = 0.0
        qrr_prov = None
        if stage.rectifier and stage.rectifier in parts:
            diode_part = parts[stage.rectifier]
            is_schottky = bool(_SCHOTTKY_RE.search(text(diode_part)))
            qrr_nc = 3.0 if is_schottky else 25.0
            qrr_prov = make_provenance(
                qrr_nc,
                "power_tree_derived",
                "medium",
                f"External catch diode {stage.rectifier} "
                f"({'Schottky Qrr ~3 nC' if is_schottky else 'PN/fast-recovery Qrr ~25 nC'})",
            )

        sw_prov: dict[str, dict] = {
            "frequency_hz": details["fsw_provenance"],
            "inductance_h": ind_prov,
            "rise_ns": rise_prov,
            "fall_ns": fall_prov,
            "dead_ns": dead_prov,
            "topology": make_provenance(
                stage.kind,
                "datasheet_catalog" if details.get("spec") is not None else "power_tree_derived",
                details["spec"].confidence if details.get("spec") is not None else "medium",
                f"{details['spec'].canonical_name} ({details['spec'].datasheet_ref})"
                if details.get("spec") is not None
                else f"Inferred {stage.kind} switcher from SW/inductor topology",
            ),
        }
        if qrr_prov is not None:
            sw_prov["qrr_nc"] = qrr_prov

        conf = dict(
            net=stage.switch,
            topology=stage.kind,
            vin_v=vin,
            vout_v=vout,
            inductance_h=ind_h,
            frequency_hz=freq,
            rise_ns=rise_ns,
            fall_ns=fall_ns,
            dead_ns=dead_ns,
            qrr_nc=qrr_nc,
            current_a=(sum(currents[stage.dst].values()) or 0.1) / phase_count,
            field_provenance=sw_prov,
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
        ind_tag = (
            "value" if (inductance_raw or (ind_spec and ind_spec.inductance_h)) else "estimate"
        )
        draft.record(
            stage.ref,
            "medium" if loops else "low",
            f"{summary}; L={conf['inductance_h']:g} H ({ind_tag}), "
            f"fs={freq:g} Hz; verify L, frequency, transition times and branch weights",
        )
        draft.analysis.setdefault("switchers", []).append(conf)
    _track("hot_loop_trace", started, len(switches))


_NICE_CURRENT_STEPS: tuple[float, ...] = (
    0.02,
    0.05,
    0.1,
    0.15,
    0.2,
    0.25,
    0.3,
    0.5,
    0.8,
    1.0,
    1.5,
    2.0,
    3.0,
    5.0,
    8.0,
    10.0,
    15.0,
    20.0,
    30.0,
    50.0,
)
_ADDRESSABLE_LED_RE = re.compile(r"WS281\d|SK6812|APA102|XL-1010RGB|XL-1615RGB", re.I)
_INDICATOR_LED_RE = re.compile(
    r"^LED\d|(?<![A-Z])LED[-_ ]?(?:SMD|TH|0[2468]0[1235]|1206)|发光二极管|指示灯|NCD0[68]0[35]",
    re.I,
)
_BUZZER_RE = re.compile(r"^(?:BZ|BUZ|BUZZER|LS|SPK)\d|BUZZER|蜂鸣器|扬声器|喇叭", re.I)
_RELAY_RE = re.compile(r"^(?:RLY|RELAY)\d|RELAY|继电器|HF\d{2,3}F|G[256][RLK]-", re.I)
_OPTO_RE = re.compile(r"^(?:OC|OPT|U_OPT)\d|PC817|EL817|TLP\d{3,4}|6N13\d|光耦", re.I)
_DISPLAY_RE = re.compile(r"^(?:OLED|LCD|TFT|DISP)\d|OLED|TFT|显示屏|数码管", re.I)
_TYPE_C_RE = re.compile(r"TYPE[-_ ]?C|USB[-_ ]?C\b|USBC", re.I)


def _snap_nice_limit_a(value: float, *, minimum: float = 0.02) -> float:
    target = max(float(minimum), float(value))
    for step in _NICE_CURRENT_STEPS:
        if step >= target - 1e-9:
            return step
    return round(target, 2)


def _category_limit_from_reason(reason: str, current_a: float) -> float:
    low = reason.lower()
    if "backup" in low:
        return 0.005
    if "soc/ap core" in low:
        return 1.5
    if "soc/fpga" in low:
        return 1.0
    if "ddr" in low:
        return 0.6
    if "wi-fi" in low or "ble" in low or "rf" in low:
        return 0.5
    if "ethernet" in low or "usb hub" in low:
        return 0.2
    if "audio" in low or "digital ic" in low:
        return 0.25
    if "mcu" in low:
        return 0.15
    if "usb-uart" in low or "flash" in low or "peripheral" in low:
        return 0.05
    if "logic/analog/sensor" in low:
        return 0.03
    return _snap_nice_limit_a(max(0.02, current_a * 2.5))


def _led_series_resistor_ohm(part, rail_net: str, parts: dict | None, grounds: set[str]) -> float | None:
    if not part or not parts or len(part.pins) != 2:
        return None
    other_pins = [p for p in part.pins if p.net and p.net != rail_net and p.net not in grounds]
    if len(other_pins) != 1:
        return None
    junction = other_pins[0].net
    for cand in parts.values():
        if cand.ref == part.ref or cand.kind != "resistor" or len(cand.pins) != 2:
            continue
        if cand.placement and cand.placement.dnp:
            continue
        c_nets = {p.net for p in cand.pins if p.net}
        if junction in c_nets:
            ohm = resistor(cand)
            if ohm is not None and 10.0 <= ohm <= 200_000.0:
                return float(ohm)
    return None


def _estimate_component_load_for_rail(
    ref: str,
    net: str,
    v_rail: float,
    *,
    part,
    comp: Component | None,
    parts: dict | None,
    grounds: set[str],
    existing_flow: dict[str, float],
    rail_load_limits: dict[str, float],
    load_prov_map: dict[str, dict],
    regulators: list,
) -> tuple[float, float, str, str]:
    """Return `(current_a, limit_a, source_tag, basis_text)` for a candidate load component."""
    if ref in existing_flow and existing_flow[ref] > 0:
        cur = round(float(existing_flow[ref]), 6)
        lp = load_prov_map.get(f"{ref}.{net}", {})
        cur_prov = lp.get("current_a", {}) if isinstance(lp, dict) else {}
        src = str(cur_prov.get("source") or "power_tree_derived")
        basis = str(cur_prov.get("basis") or f"Downstream load flow on {net} ({cur:g} A)")
        if ref in rail_load_limits and rail_load_limits[ref] > 0:
            lim = float(rail_load_limits[ref])
        else:
            downstream_regs = [
                r
                for r in regulators
                if getattr(r, "refdes", None) == ref and getattr(r, "input_net", None) == net
            ]
            if downstream_regs:
                lim_sum = 0.0
                for rg in downstream_regs:
                    r_imax = float(getattr(rg, "iout_max_a", None) or 0.0)
                    if r_imax <= 0:
                        r_imax = max(0.5, cur * 2.0)
                    r_kind = str(getattr(rg, "kind", "ldo") or "ldo").lower()
                    iq = float(getattr(rg, "quiescent_current_a", 0.0) or 0.0)
                    if r_kind == "ldo":
                        lim_sum += r_imax + iq
                    else:
                        vout = abs(float(getattr(rg, "voltage_v", v_rail) or v_rail))
                        eta = max(float(getattr(rg, "efficiency_pct", 85.0) or 85.0) / 100.0, 0.5)
                        lim_sum += r_imax * (vout / max(v_rail, 0.2)) / eta + iq
                lim = round(max(lim_sum, cur * 1.25), 4)
            else:
                lim = max(
                    _category_limit_from_reason(basis, cur),
                    _snap_nice_limit_a(cur * 1.25),
                )
        return cur, lim, src, basis

    attrs = {}
    val_str = ""
    mpn_str = ""
    sym_str = ""
    fp_str = ""
    if part is not None:
        attrs.update(part.device)
        val_str = part.value or ""
        mpn_str = part.model or ""
        sym_str = part.symbol or ""
        fp_str = part.footprint or ""
        declared = read_amps(part, "operating_current_a")
        if declared is None:
            declared = read_amps(part, "supply_current")
        if declared is not None and declared > 0:
            lim = float(rail_load_limits.get(ref) or _snap_nice_limit_a(declared * 2.0))
            return round(declared, 6), lim, "board_attribute", f"{ref} declared supply_current"
    if comp is not None:
        attrs = {**comp.attributes, **attrs}
        val_str = val_str or comp.value or ""
        fp_str = fp_str or comp.footprint_name or comp.footprint or ""
        mpn_str = mpn_str or str(
            comp.attributes.get("Manufacturer Part")
            or comp.attributes.get("MPN")
            or comp.attributes.get("model")
            or ""
        )

    has_identity = bool(val_str.strip() or mpn_str.strip() or sym_str.strip())
    spec = (
        lookup_load_spec(
            refdes=ref,
            value=val_str,
            mpn=mpn_str,
            name=sym_str,
            footprint=fp_str,
            attributes=attrs,
        )
        if has_identity
        else None
    )
    if spec is not None:
        p = spec.params
        i_typ = p.get("i_typ_a") if p.get("i_typ_a") is not None else p.get("iq_operating_a")
        if i_typ is not None and float(i_typ) > 0:
            cur = round(float(i_typ), 6)
            i_max = p.get("i_max_a")
            lim = (
                float(i_max)
                if i_max is not None and float(i_max) > 0
                else _snap_nice_limit_a(max(0.02, cur * 2.5))
            )
            return (
                cur,
                max(lim, round(cur, 4)),
                "datasheet_catalog",
                f"{spec.canonical_name} ({spec.datasheet_ref}) i_typ={cur:g} A",
            )

    desc = " ".join(
        x for x in (ref, mpn_str, val_str, sym_str, fp_str, *(str(v) for v in attrs.values())) if x
    )
    p_kind = part.kind if part is not None else ""

    if _ADDRESSABLE_LED_RE.search(desc):
        return 0.015, 0.06, "heuristic_default", "Addressable RGB LED typical 15 mA (max 60 mA)"
    if _INDICATOR_LED_RE.search(ref) or _INDICATOR_LED_RE.search(desc):
        r_ohm = _led_series_resistor_ohm(part, net, parts, grounds)
        if r_ohm is not None:
            vf = 1.8 if v_rail <= 2.5 else (3.0 if re.search(r"BLUE|WHITE|蓝|白", desc, re.I) else 2.0)
            i_led = round(min(0.03, max(0.0005, max(v_rail - vf, 0.3) / r_ohm)), 5)
            lim = max(0.02, round(i_led * 1.5, 4))
            return (
                i_led,
                lim,
                "power_tree_derived",
                f"Indicator LED ({v_rail:g} V - {vf:g} V) / {r_ohm:g} Ω = {i_led * 1e3:.3g} mA",
            )
        return 0.005, 0.02, "heuristic_default", "Indicator LED default 5 mA (max 20 mA)"
    if _BUZZER_RE.search(ref) or _BUZZER_RE.search(desc):
        return 0.03, 0.06, "heuristic_default", "Buzzer/audio transducer default 30 mA"
    if _RELAY_RE.search(ref) or _RELAY_RE.search(desc):
        return 0.04, 0.08, "heuristic_default", "Relay coil default 40 mA"
    if _OPTO_RE.search(ref) or _OPTO_RE.search(desc):
        return 0.005, 0.02, "heuristic_default", "Optocoupler input/output default 5 mA"
    if _DISPLAY_RE.search(ref) or _DISPLAY_RE.search(desc):
        return 0.04, 0.15, "heuristic_default", "Display module default 40 mA"
    if p_kind == "clock_source" or re.match(r"^(?:OSC|Y|X)\d", ref, re.I):
        return 0.008, 0.02, "heuristic_default", "Active crystal oscillator default 8 mA"
    if re.match(r"^(?:Q|M|VT)\d", ref, re.I):
        if _SMALL_SIGNAL_BJT_RE.search(desc):
            return 0.002, 0.02, "heuristic_default", "Small-signal BJT/MOSFET switch prior 2 mA"
        return 0.02, 0.1, "heuristic_default", "Discrete transistor/MOSFET stage default 20 mA"
    if re.search(r"SGM3157|LMV358|LMV321|74HC4052", desc, re.I):
        return 0.001, 0.01, "heuristic_default", "Low-power CMOS analog switch / op-amp prior 1 mA"
    if re.search(r"R7FA2E\d|STM32G0\d\d|CW32F0\d\d", desc, re.I):
        return 0.012, 0.05, "heuristic_default", "Low-power Cortex-M0/M23 MCU active prior 12 mA"
    if p_kind == "connector" or re.match(r"^(?:J|H|HDR|CN|CON|P|FPC|USB)\d", ref, re.I):
        if net.upper().endswith("VBAT"):
            return 0.001, 0.02, "heuristic_default", "Backup battery header default 1 mA"
        return 0.05, 0.5, "heuristic_default", "Expansion/interface connector default 50 mA"
    if p_kind == "resistor" or re.match(r"^R\d", ref, re.I):
        r_ohm = resistor(part) if part is not None else resistance(val_str)
        if r_ohm is not None and r_ohm > 0:
            i_r = round(min(0.1, max(0.0005, v_rail / max(r_ohm, 10.0))), 5)
            return (
                i_r,
                _snap_nice_limit_a(max(0.02, i_r * 2.0)),
                "board_attribute",
                f"Resistive branch {v_rail:g} V / {r_ohm:g} Ω",
            )
        return 0.005, 0.02, "heuristic_default", "Resistive load branch default 5 mA"
    if part is not None:
        typ_a, reason = _load_prior(part, net)
        return (
            round(float(typ_a), 6),
            _category_limit_from_reason(reason, float(typ_a)),
            "heuristic_default",
            reason,
        )
    if re.match(r"^(?:U|IC)\d", ref, re.I):
        if net.upper().endswith("VBAT"):
            return 2e-6, 0.005, "heuristic_default", "Backup domain prior"
        return 0.035, 0.15, "heuristic_default", "IC load active prior 35 mA"
    return 0.01, 0.05, "heuristic_default", "Component load prior 10 mA"


def _estimate_source_capability(
    ref: str,
    net: str,
    v_rail: float,
    total_load_a: float,
    *,
    part,
    comp: Component | None,
    regulators: list,
    series_links: list,
    upstream_limits: dict[str, float],
) -> tuple[float, str, str, str]:
    """Return `(rating_a, role_label_zh, source_tag, basis_text)` for a rail source component."""
    for rg in regulators:
        if getattr(rg, "refdes", None) == ref and getattr(rg, "output_net", None) == net:
            r_kind = str(getattr(rg, "kind", "switcher") or "switcher").lower()
            role_zh = {
                "source": "外部供电入口",
                "ldo": "LDO 稳压输出",
                "switcher": "开关稳压输出",
                "isolated": "隔离电源输出",
            }.get(r_kind, "稳压输出")
            imax = getattr(rg, "iout_max_a", None)
            if imax is not None and float(imax) > 0:
                fp = getattr(rg, "field_provenance", {}) or {}
                ip = fp.get("iout_max_a", {}) if isinstance(fp, dict) else {}
                return (
                    float(imax),
                    role_zh,
                    str(ip.get("source") or "datasheet_catalog"),
                    str(ip.get("basis") or f"{ref} rated output {float(imax):g} A"),
                )
    for sl in series_links:
        if getattr(sl, "refdes", None) == ref and getattr(sl, "output_net", None) == net:
            in_net = getattr(sl, "input_net", "") or ""
            up_lim = upstream_limits.get(in_net)
            rating = float(up_lim) if up_lim and up_lim > 0 else _snap_nice_limit_a(max(1.0, total_load_a * 1.5))
            return (
                rating,
                "串联导通支路",
                "power_tree_derived",
                f"Pass-through series link {ref} from {in_net or 'upstream'} ({rating:g} A)",
            )

    attrs = {}
    val_str = ""
    mpn_str = ""
    sym_str = ""
    fp_str = ""
    if part is not None:
        attrs.update(part.device)
        val_str = part.value or ""
        mpn_str = part.model or ""
        sym_str = part.symbol or ""
        fp_str = part.footprint or ""
    if comp is not None:
        attrs = {**comp.attributes, **attrs}
        val_str = val_str or comp.value or ""
        fp_str = fp_str or comp.footprint_name or comp.footprint or ""
        mpn_str = mpn_str or str(
            comp.attributes.get("Manufacturer Part")
            or comp.attributes.get("MPN")
            or comp.attributes.get("model")
            or ""
        )

    has_identity = bool(val_str.strip() or mpn_str.strip() or sym_str.strip())
    if has_identity:
        reg_spec = lookup_regulator_spec(
            refdes=ref,
            value=val_str,
            mpn=mpn_str,
            name=sym_str,
            footprint=fp_str,
            attributes=attrs,
        )
        if reg_spec is not None and reg_spec.params.get("iout_max_a") is not None:
            imax = float(reg_spec.params["iout_max_a"])
            role_zh = "LDO 稳压输出" if reg_spec.category == "ldo" else "稳压/配电开关"
            return (
                imax,
                role_zh,
                "datasheet_catalog",
                f"{reg_spec.canonical_name} ({reg_spec.datasheet_ref}): Iout_max={imax:g} A",
            )
        gen_spec = match_component_spec(
            refdes=ref,
            value=val_str,
            mpn=mpn_str,
            name=sym_str,
            footprint=fp_str,
            attributes=attrs,
        )
        if gen_spec is not None:
            for k in ("iout_max_a", "id_max_a", "i_rated_a", "i_max_a"):
                if gen_spec.params.get(k) is not None and float(gen_spec.params[k]) > 0:
                    imax = float(gen_spec.params[k])
                    return (
                        imax,
                        "电源开关/功率管" if gen_spec.category == "diode_mosfet" else "供电器件",
                        "datasheet_catalog",
                        f"{gen_spec.canonical_name} ({gen_spec.datasheet_ref}): {k}={imax:g} A",
                    )

    desc = " ".join(
        x for x in (ref, mpn_str, val_str, sym_str, fp_str, *(str(v) for v in attrs.values())) if x
    )
    if re.match(r"^USB\d", ref, re.I) or "USB" in desc.upper() or "VBUS" in net.upper():
        if _TYPE_C_RE.search(desc):
            return 1.5, "USB Type-C 供电入口", "interface_profile", "USB Type-C native VBUS budget 1.5 A"
        return 0.5, "USB 供电入口", "interface_profile", "USB 2.0 VBUS default budget 0.5 A"
    if re.search(r"XT90", desc, re.I):
        return 45.0, "大电流电源接口", "interface_profile", "XT90 connector rated budget 45 A"
    if re.search(r"XT60", desc, re.I):
        return 30.0, "大电流电源接口", "interface_profile", "XT60 connector rated budget 30 A"
    if re.search(r"XT30", desc, re.I):
        return 15.0, "大电流电源接口", "interface_profile", "XT30 connector rated budget 15 A"
    if _DC_POWER_CONN_RE.search(desc) or re.match(r"^(?:DC|PWR)\d", ref, re.I):
        return (
            _snap_nice_limit_a(max(2.0, total_load_a * 1.5)),
            "外部直流电源接口",
            "interface_profile",
            "DC power entry connector budget",
        )
    if net.upper().endswith("VBAT") and total_load_a <= 0.01:
        return 0.05, "备份电池供电口", "heuristic_default", "Backup battery rail default budget 50 mA"
    if re.match(r"^(?:BAT|BT)\d", ref, re.I):
        return (
            _snap_nice_limit_a(max(1.0, total_load_a * 1.5)),
            "电池供电入口",
            "interface_profile",
            "Battery connector default budget",
        )
    if is_external_power_entry_ref(ref) or (part is not None and part.kind == "connector"):
        return (
            _snap_nice_limit_a(max(1.0, total_load_a * 1.5)),
            "外部连接器供电端",
            "heuristic_default",
            "External power connector default budget",
        )
    if re.search(r"TO[-_ ]?263|D2PAK|TO[-_ ]?220", fp_str, re.I):
        return 3.0, "大功率稳压/开关管", "package_template", f"{fp_str} power package budget 3.0 A"
    if re.search(r"TO[-_ ]?252|DPAK|ESOP[-_ ]?8|SOIC[-_ ]?8", fp_str, re.I):
        return 2.0, "中功率稳压/开关器件", "package_template", f"{fp_str} package budget 2.0 A"
    if re.search(r"SOT[-_ ]?223", fp_str, re.I):
        return 1.0, "线性稳压器 (SOT-223)", "package_template", "SOT-223 LDO package budget 1.0 A"
    if re.search(r"SOT[-_ ]?89", fp_str, re.I):
        return 0.5, "线性稳压器 (SOT-89)", "package_template", "SOT-89 LDO package budget 0.5 A"
    if re.match(r"^(?:Q|M|VT)\d", ref, re.I):
        return (
            _snap_nice_limit_a(max(1.0, total_load_a * 1.5)),
            "电源开关管",
            "package_template",
            "Discrete pass MOSFET/transistor default budget",
        )
    if (part is not None and part.kind == "inductor_bead") or re.match(r"^(?:L|FB)\d", ref, re.I):
        return (
            _snap_nice_limit_a(max(1.0, total_load_a * 1.5)),
            "滤波电感/磁珠供电端",
            "package_template",
            "Inductor/ferrite bead branch default budget",
        )
    if re.search(r"SOT[-_ ]?23|SC[-_ ]?70|DFN|QFN", fp_str, re.I):
        rating = 0.5 if "LDO" in desc.upper() else 1.0
        return (
            _snap_nice_limit_a(max(rating, total_load_a * 1.25)),
            "板载稳压/电源芯片",
            "package_template",
            f"{fp_str or ref} regulator package budget",
        )
    return (
        _snap_nice_limit_a(max(1.0, total_load_a * 1.5)),
        "供电端",
        "heuristic_default",
        f"Estimated rail supply budget for {net}",
    )


def compute_relative_load_weights(
    sink_refs: list[str],
    currents_by_ref: dict[str, float],
    explicit_weights: dict[str, float] | None = None,
) -> dict[str, float]:
    """Derive clean, non-empty relative current-sharing weights for all active rail sinks."""
    explicit = {
        k: float(v)
        for k, v in (explicit_weights or {}).items()
        if v is not None and isfinite(float(v)) and float(v) > 0
    }
    if not sink_refs:
        return dict(explicit)
    pos_vals = [
        float(currents_by_ref[r])
        for r in sink_refs
        if r in currents_by_ref and isfinite(float(currents_by_ref[r])) and float(currents_by_ref[r]) > 0
    ]
    out: dict[str, float] = {}
    if len(sink_refs) == 1 or not pos_vals or max(pos_vals) <= min(pos_vals) * 1.02:
        for r in sink_refs:
            out[r] = explicit.get(r, 1.0)
        return out
    min_i = min(pos_vals)
    max_i = max(pos_vals)
    sum_i = sum(pos_vals)
    for r in sink_refs:
        if r in explicit:
            out[r] = explicit[r]
            continue
        cur = float(currents_by_ref.get(r) or min_i)
        if max_i / min_i <= 50.0:
            out[r] = round(max(0.1, cur / min_i), 2)
        else:
            out[r] = round(max(0.01, cur / sum_i), 4)
    return out


def populate_rail_role_defaults(intent, board=None, parts: dict | None = None) -> dict[str, dict]:
    """Populate `analysis['inference']['role_defaults']` so every rail's source/load UI is pre-filled."""
    comp_by_ref = (
        {c.refdes: c for c in board.components if c.refdes and not c.dnp}
        if board is not None
        else {}
    )
    pads_by_net: dict[str, list[str]] = {}
    if board is not None:
        for pad in board.pads:
            if pad.net and pad.refdes:
                pads_by_net.setdefault(pad.net, []).append(pad.refdes)
    grounds = set(intent.ground_nets or ())
    if board is not None:
        grounds.update(n for n, info in board.nets.items() if info.is_ground)

    inf = intent.analysis.setdefault("inference", {})
    existing_load_flow = inf.get("load_flow_a") if isinstance(inf.get("load_flow_a"), dict) else {}
    load_prov_map = inf.get("load_provenance") if isinstance(inf.get("load_provenance"), dict) else {}
    role_defaults: dict[str, dict] = {}
    upstream_limits: dict[str, float] = {}

    power_tree_stages = {
        x.refdes for x in (*intent.regulators, *intent.series_links)
    } | {p.refdes for r in intent.regulators for p in r.phases}
    diss_map = inf.setdefault("device_dissipation_w", {})
    basis_map = inf.setdefault("device_power_basis", {})
    unresolved_loads: dict[str, list[tuple[float, float]]] = defaultdict(list)

    for rail in intent.rails:
        if rail.supply_limit_a is not None and rail.supply_limit_a > 0:
            upstream_limits[rail.net] = float(rail.supply_limit_a)

    for rail in intent.rails:
        net = rail.net
        if (
            rail.nominal_voltage_v is None
            and not rail.confirmed
            and rail.role_source in {"schematic", "pcb_topology"}
            and (prior := supply_voltage_prior(net))
        ):
            rail.nominal_voltage_v = prior
            rail.voltage_inferred = True
            rail.field_provenance["nominal_voltage_v"] = make_provenance(
                prior,
                "heuristic_default",
                "low",
                f"Supply voltage prior for {net}, verify operating point",
            )
        v_rail = abs(
            float(
                rail.nominal_voltage_v
                if rail.nominal_voltage_v is not None
                else (guess_voltage_from_net_name(net) or 3.3)
            )
        )
        sense_refs = inf.get("sense_refs", {}).get(net, ())
        net_refs = sorted(
            set(rail.source_refs)
            | set(rail.load_refs)
            | set(rail.optional_load_refs)
            | set(pads_by_net.get(net, ()))
        )
        cap_set = set(rail.decoupling_cap_refs)
        src_set = set(rail.source_refs)
        net_flow = existing_load_flow.get(net) if isinstance(existing_load_flow.get(net), dict) else {}

        load_currents: dict[str, float] = {}
        load_limits: dict[str, float] = {}
        load_sources: dict[str, str] = {}
        load_bases: dict[str, str] = {}

        for ref in net_refs:
            if ref in cap_set or ref in sense_refs:
                continue
            part = parts.get(ref) if isinstance(parts, dict) else None
            comp = comp_by_ref.get(ref)
            if ref in rail.sink_currents and rail.sink_currents[ref] > 0:
                cur = float(rail.sink_currents[ref])
                lim = float(
                    rail.load_limits_a.get(ref) or _snap_nice_limit_a(max(0.02, cur * 2.0))
                )
                src_tag = "user"
                basis = "Declared sink_currents"
            else:
                cur, lim, src_tag, basis = _estimate_component_load_for_rail(
                    ref,
                    net,
                    v_rail,
                    part=part,
                    comp=comp,
                    parts=parts,
                    grounds=grounds,
                    existing_flow=net_flow,
                    rail_load_limits=rail.load_limits_a,
                    load_prov_map=load_prov_map,
                    regulators=intent.regulators,
                )
            if ref in rail.load_limits_a and rail.load_limits_a[ref] > 0:
                lim = float(rail.load_limits_a[ref])
            load_currents[ref] = cur
            load_limits[ref] = lim
            load_sources[ref] = src_tag
            load_bases[ref] = basis

        def _is_shunt_clamp_or_cap(r_ref: str) -> bool:
            p_obj = parts.get(r_ref) if isinstance(parts, dict) else None
            c_obj = comp_by_ref.get(r_ref)
            if p_obj is not None and p_obj.kind in {"capacitor", "mechanical", "test_point"}:
                return True
            meta = " ".join(
                x
                for x in (
                    p_obj.value if p_obj else "",
                    p_obj.model if p_obj else "",
                    p_obj.footprint if p_obj else "",
                    c_obj.value if c_obj else "",
                    (c_obj.footprint_name or c_obj.footprint) if c_obj else "",
                )
                if x
            )
            if re.match(r"^(?:D|TVS|ESD|ZD)\d", r_ref, re.I) or (
                p_obj is not None and p_obj.kind == "diode_esd"
            ):
                if not re.match(r"^LED\d", r_ref, re.I) and "LED" not in meta.upper():
                    return True
            if re.search(r"CAP[-_]TH|\d+\s*[uUnNpP][fF]\b|SMTSO|螺丝|定位孔|安装孔", meta):
                return True
            return False

        active_sinks = [
            r
            for r in rail.load_refs
            if r not in src_set and r not in cap_set and not _is_shunt_clamp_or_cap(r)
        ]
        total_sink_i = round(sum(load_currents.get(r, 0.0) for r in active_sinks), 6)
        weights = compute_relative_load_weights(active_sinks, load_currents, rail.sink_weights)

        source_roles: dict[str, dict] = {}
        best_supply: tuple[int, float, str, str] | None = None
        src_rank = {
            "datasheet_catalog": 4,
            "board_attribute": 3,
            "power_tree_derived": 2,
            "interface_profile": 2,
            "package_template": 1,
            "heuristic_default": 0,
        }
        for s_ref in rail.source_refs:
            part = parts.get(s_ref) if isinstance(parts, dict) else None
            comp = comp_by_ref.get(s_ref)
            rating_a, role_zh, s_src, s_basis = _estimate_source_capability(
                s_ref,
                net,
                v_rail,
                total_sink_i,
                part=part,
                comp=comp,
                regulators=intent.regulators,
                series_links=intent.series_links,
                upstream_limits=upstream_limits,
            )
            source_roles[s_ref] = {
                "label_zh": role_zh,
                "rating_a": rating_a,
                "source": s_src,
                "basis": s_basis,
            }
            cand = (src_rank.get(s_src, 0), rating_a, s_src, s_basis)
            if best_supply is None or (cand[0], -cand[1]) > (best_supply[0], -best_supply[1]):
                best_supply = cand

        if rail.supply_limit_a is not None and rail.supply_limit_a > 0:
            sup_a = float(rail.supply_limit_a)
            sup_prov = (rail.field_provenance or {}).get("supply_limit_a") or {}
            sup_src = str(sup_prov.get("source") or "datasheet_catalog")
            sup_basis = str(sup_prov.get("basis") or f"{net} rated supply budget {sup_a:g} A")
        elif best_supply is not None:
            _, sup_a, sup_src, sup_basis = best_supply
        else:
            sup_a = _snap_nice_limit_a(max(1.0, total_sink_i * 1.5))
            sup_src = "heuristic_default"
            sup_basis = f"Estimated rail supply budget for {net}"

        upstream_limits[net] = sup_a
        if rail.suggested_current_a is None and total_sink_i > 0:
            rail.suggested_current_a = total_sink_i
            rail.field_provenance["suggested_current_a"] = make_provenance(
                total_sink_i,
                "power_tree_derived",
                "low",
                f"Estimated sum of {len(active_sinks)} load(s) on {net} ({total_sink_i:g} A)",
            )

        # A source reference may simply be a GPIO, a switch terminal or
        # the far end of a bead. Never invent efficiency, headroom or Rds(on)
        # from the role. Only a real converter or series-link model may
        # allocate its self-loss. Keep operating estimates separate from DC
        # sink_currents, which can describe a copper stress pattern.
        for ref in active_sinks:
            part = parts.get(ref) if isinstance(parts, dict) else None
            if (
                part is None
                or part.kind not in {"mcu_soc", "transceiver_ic"}
                or ref in power_tree_stages
                or ref in diss_map
                or ref in rail.sink_currents
                or load_sources.get(ref) not in {"datasheet_catalog", "board_attribute"}
                or rail.nominal_voltage_v is None
                or net.upper().endswith("VBAT")
            ):
                continue
            current = load_currents.get(ref, 0.0)
            if current > 0 and v_rail > 0:
                unresolved_loads[ref].append((v_rail, current))

        role_defaults[net] = {
            "supply_limit_a": sup_a,
            "supply_source": sup_src,
            "supply_basis": sup_basis,
            "total_load_current_a": total_sink_i,
            "load_currents_a": load_currents,
            "load_limits_a": load_limits,
            "sink_weights": weights,
            "load_sources": load_sources,
            "load_bases": load_bases,
            "source_roles": source_roles,
        }

    # A part-wide current cannot be multiplied by every attached voltage,
    # nor attributed to whichever net sorted first. Ambiguous supplies need
    # a package model, per-rail operating currents or an explicit wattage.
    for ref, candidates in unresolved_loads.items():
        if len(candidates) == 1:
            volts, amps = candidates[0]
            diss_map[ref] = round(volts * amps, 6)
            basis_map[ref] = f"load_power: {volts:g}V * {amps:g}A"

    if role_defaults:
        inf["role_defaults"] = role_defaults
    return role_defaults
