"""Periodic converter spectra and reciprocal lossy-line receiver analysis."""

import math
import re
from dataclasses import dataclass, field, fields
from typing import Any

import numpy as np
import shapely
from scipy.spatial.distance import cdist
from shapely import STRtree, linestrings, prepare, union_all
from shapely.geometry import LineString, MultiPoint

from eprjphys.core.component_catalog import (
    lookup_victim_spec,
    make_provenance,
    match_component_spec,
)
from eprjphys.core.intent import is_ground_net_name, is_power_net_name
from eprjphys.core.net_classification import guess_voltage_from_net_name, is_power_or_supply_net
from eprjphys.core.passive_fields import resistance
from eprjphys.core.units import CU_RHO_20C, NOMINAL_1OZ_COPPER_M

from .mesh_25d import (
    BoardDiscretization,
    ViaClearances,
)
from .mesh_geometry import (
    board_layer_z_positions_mm,
    to_polygon_geom,
)
from .parallel_pool import ParallelSweepExecutor
from .pdn_network import _contact, _CopperBlock
from .pdn_transient import scope_filter
from .peec_25d import (
    EPS,
    MU,
    cross_section,
    mirror_z,
    mutual_h,
    rectangular_mutual_h,
    rectangular_self_h,
    shielding,
)
from .power_tree import terminals
from .progressive_hooks import check_solver_cancelled


@dataclass(frozen=True)
class _Plane:
    layer: str
    z_mm: float
    thickness_m: float
    copper: object

    def surface_m(self, from_z_m):
        z = self.z_mm * 1e-3
        return z + np.copysign(self.thickness_m / 2, from_z_m - z)


def _ground_planes(board, z):
    # Never bridge a slot by merging different nets or a projected layer stack.
    groups = {}
    thickness = {
        layer.name: layer.thickness_m or NOMINAL_1OZ_COPPER_M for layer in board.copper_layers()
    }
    twin_cache: dict[tuple, list[tuple[Any, bytes]]] = {}
    for p in board.polygons:
        if p.layer in z and (
            is_ground_net_name(p.net) or (p.net in board.nets and board.nets[p.net].is_ground)
        ):
            geom = None
            if len(p.holes_mm) >= 16 and len(p.exterior_mm) >= 3:
                sig = (
                    len(p.exterior_mm),
                    len(p.holes_mm),
                    p.exterior_mm[0],
                    p.holes_mm[0][0] if p.holes_mm[0] else None,
                )
                for prev_p, prev_wkb in twin_cache.get(sig, ()):
                    if prev_p.exterior_mm == p.exterior_mm and prev_p.holes_mm == p.holes_mm:
                        geom = shapely.from_wkb(prev_wkb)
                        break
                if geom is None:
                    geom = to_polygon_geom(p)
                    twin_cache.setdefault(sig, []).append((p, shapely.to_wkb(geom)))
            else:
                geom = to_polygon_geom(p)
            groups.setdefault((p.layer, p.net), []).append(geom)
    planes = []
    clearance = getattr(board.design_rules, "min_clearance_mm", None) or 0.1
    for (layer, net), pieces in groups.items():
        copper = pieces[0] if len(pieces) == 1 else union_all(pieces)
        vias = [
            v
            for v in board.vias
            if v.start_layer in z
            and v.end_layer in z
            and min(z[v.start_layer], z[v.end_layer])
            <= z[layer]
            <= max(z[v.start_layer], z[v.end_layer])
        ]
        if vias:
            copper = ViaClearances(vias, clearance).subtract(copper, net, quad_segs=8)
        prepare(copper)
        planes.append(_Plane(layer, z[layer], thickness[layer], copper))
    return planes


def _loop_reference(planes, a, b, widths):
    """Only mirror a loop fully on one side of a continuous ground pour."""
    if not planes or not len(a):
        return None
    points = np.vstack((a, b)) * 1e3
    low, high = points[:, 2].min(), points[:, 2].max()
    footprint = MultiPoint(points[:, :2]).convex_hull.buffer(500 * max(widths))
    for p in sorted(planes, key=lambda p: abs(p.z_mm - 0.5 * (low + high))):
        # A routed return on this plane already contributes its own field.
        if low - p.thickness_m * 500 <= p.z_mm <= high + p.thickness_m * 500:
            continue
        if p.copper.covers(footprint):
            return p
    return None


@dataclass
class Switcher:
    net: str
    topology: str = "buck"
    vin_v: float = 5
    vout_v: float = 1.2
    current_a: float = 1
    frequency_hz: float = 500e3
    rise_ns: float = 4
    fall_ns: float = 6
    inductance_h: float = 2.2e-6
    phases: int = 1
    coss_pf: float = 150
    copper_pf: float = 10
    qrr_nc: float = 0
    dead_ns: float = 5
    loop_nh: float = 2
    loop_ohm: float = 0.03
    shared_ohm: float = 0
    shielded: bool = True
    turns: int = 3
    coil_radius_mm: float = 1
    winding_axis: tuple = (0, 0, 1)
    coil_mm: list = field(default_factory=list)
    hot_loops: list = field(default_factory=list)
    ripple_net: str = ""
    ripple_ref: str = ""
    plane_images: bool = True
    field_provenance: dict = field(default_factory=dict)


_SWITCHER_FIELD_NAMES: frozenset[str] = frozenset(f.name for f in fields(Switcher))
_ANALOG_NET_RE = re.compile(
    r"(?:^|[_./-])(?:ADC\d*|AIN\d*|AOUT\d*|VREF\w*|AREF\w*|MIC\w*|AUD(?:IO)?\w*|"
    r"LINE[_]?[LR]|AMP\w*|DAC\d*|ISNS\w*|VSNS\w*|SENSE\w*|NTC\d*|TEMP\d*|OPA\w*|PGA\w*|VCM)(?:$|[_./-])",
    re.I,
)
_OPEN_DRAIN_NET_RE = re.compile(
    r"(?:^|[_./-])(?:I2C\d*[_]?(?:SCL|SDA)|SCL\d*|SDA\d*|SMBUS\w*|SMCLK|SMDAT|"
    r"INT\d*_?N?|IRQ\d*_?N?|ALERT_?N?|PG|PGOOD|OD_\w*|1WIRE|DQ|NRST|RESET_?N?|RST_?N?)(?:$|[_./-])",
    re.I,
)
_LVDS_DIFF_NET_RE = re.compile(
    r"(?:^|[_./-])(?:LVDS\w*|HDMI\w*|TMDS\w*|MIPI\w*|DSI\w*|CSI\w*|PCIE\w*|SATA\w*|"
    r"USB\d*[_]?D[PM]|D[+-]|DP\d*|DM\d*|ETH[_]?[RT]X\w*|MDI\w*|CAN[HL]\d*|RS485\w*|"
    r"(?:TX|RX|CLK|DATA)\d*[_]?[PN])(?:$|[_./-])",
    re.I,
)
_SCHOTTKY_DIODE_RE = re.compile(
    r"SCHOTTKY|肖特基|\bSS[12345][0-9]\w*|\b1N58\d\d\w*|\bB5819\w*|\bMBR\w*|\bSK[1235]\d\w*|\bSR[1235]\d\w*|\bB[1235][246]0\w*",
    re.I,
)
_FAST_REC_DIODE_RE = re.compile(
    r"FAST|RECOVERY|\bUF\d+|\bES[123]\w*|\bUS[123]\w*|\bFR\d+|\bM7\b|\bS1M\b|\b1N400\d|\b1N4148|\bBAV\d+",
    re.I,
)
_EXCLUDE_DIODE_RE = re.compile(r"TVS|ESD|ZENER|LED|稳压二极管|静电|发光", re.I)
_IC_REF_RE = re.compile(r"^(?:U|IC|MCU)\d+", re.I)
_CORE_RAIL_HINT_RE = re.compile(r"VCORE|VDD_?(?:CORE|CPU|INT|LOG|DIG)|0V\d|1V[012]", re.I)


def estimate_catch_diode_qrr_nc(
    board,
    switch_net: str,
    ground_nets: set[str] | None = None,
) -> tuple[float, dict[str, Any]] | None:
    """Estimate external async-buck catch-diode reverse recovery charge ``qrr_nc``."""
    comp_by_ref = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    sw_refs = {p.refdes for p in board.pads_on_net(switch_net) if p.refdes}
    gnds = set(ground_nets or ())
    if not gnds:
        gnds = {
            n
            for n in board.nets
            if is_ground_net_name(n) or board.nets[n].is_ground
        }
        gnds.update(p.net for p in board.pads if p.net and is_ground_net_name(p.net))
    for ref in sorted(sw_refs):
        if not ref.upper().startswith("D"):
            continue
        comp = comp_by_ref.get(ref)
        if comp is None:
            continue
        ref_nets = {p.net for p in board.pads if p.refdes == ref and p.net}
        if not (ref_nets & gnds):
            continue
        desc = " ".join(
            str(x)
            for x in (
                comp.value,
                comp.part_class,
                comp.footprint_name,
                *(comp.attributes.values() if comp.attributes else ()),
            )
            if x
        )
        if _EXCLUDE_DIODE_RE.search(desc):
            continue
        cat = match_component_spec(component=comp)
        if _SCHOTTKY_DIODE_RE.search(desc) or (
            cat is not None and "schottky" in (cat.notes or "").lower()
        ):
            qrr = 3.0
            return qrr, make_provenance(
                qrr,
                "power_tree_derived",
                "medium",
                f"Catch diode {ref} ({comp.value or 'Schottky'}): "
                "Schottky capacitive charge (~3 nC)",
            )
        if _FAST_REC_DIODE_RE.search(desc) or cat is not None:
            qrr = 25.0
            return qrr, make_provenance(
                qrr,
                "power_tree_derived",
                "medium",
                f"Catch diode {ref} ({comp.value or 'PN'}): PN/fast-recovery diode Qrr (~25 nC)",
            )
        # Generic unlabelled catch diode between SW and GND: conservative Schottky/fast midpoint.
        qrr = 10.0
        return qrr, make_provenance(
            qrr,
            "heuristic_default",
            "low",
            f"External catch diode {ref} on {switch_net}: conservative Qrr estimate (10 nC)",
        )
    return None


def _infer_victim_rail_vdd(
    board,
    net: str,
    *,
    rail_voltages: dict[str, float] | None = None,
    pads_by_ref: dict[str, list] | None = None,
    pads_by_net: dict[str, list] | None = None,
) -> tuple[float, str, str, str]:
    """Infer actual IO supply ``vdd_v`` for ICs attached to *net* instead of hardcoding 3.3 V."""
    net_pads = (
        pads_by_net.get(net, []) if pads_by_net is not None else list(board.pads_on_net(net))
    )
    attached_ics = sorted({p.refdes for p in net_pads if p.refdes and _IC_REF_RE.match(p.refdes)})
    if not attached_ics:
        return 3.3, "heuristic_default", "low", "No attached IC supply rail found; default 3.3 V IO"

    rv = rail_voltages or {}
    candidates: list[tuple[int, float, str, str]] = []
    for ref in attached_ics:
        ref_pads = (
            pads_by_ref.get(ref, [])
            if pads_by_ref is not None
            else [p for p in board.pads if p.refdes == ref]
        )
        ref_nets = {p.net for p in ref_pads if p.net and p.net != net}
        for pnet in sorted(ref_nets):
            if is_ground_net_name(pnet) or (pnet in board.nets and board.nets[pnet].is_ground):
                continue
            v = rv.get(pnet)
            if v is None and (is_power_net_name(pnet) or is_power_or_supply_net(pnet)):
                v = guess_voltage_from_net_name(pnet)
            if v is None or abs(float(v)) < 0.7 or abs(float(v)) > 15.0:
                continue
            v_abs = round(abs(float(v)), 3)
            # Prefer IO rails (1.8-5V) over low core rails (<1.5V) or >5.5V bus rails.
            is_core = bool(_CORE_RAIL_HINT_RE.search(pnet)) or v_abs < 1.5
            is_io_band = 1.5 <= v_abs <= 5.5
            priority = 0 if (is_io_band and not is_core) else (1 if is_io_band else 2)
            candidates.append((priority, v_abs, pnet, ref))
    if not candidates:
        return (
            3.3,
            "heuristic_default",
            "low",
            "Connected IC has no resolved IO supply voltage; default 3.3 V",
        )
    candidates.sort(key=lambda item: (item[0], -item[1], item[2]))
    _, vdd, pnet, ref = candidates[0]
    return (
        vdd,
        "power_tree_derived",
        "high" if pnet in rv else "medium",
        f"Inferred IO supply {vdd:g} V from {ref} rail {pnet}",
    )


def classify_victim_receiver(
    board,
    net: str,
    *,
    rail_voltages: dict[str, float] | None = None,
    comp_by_ref: dict[str, Any] | None = None,
    pads_by_ref: dict[str, list] | None = None,
    pads_by_net: dict[str, list] | None = None,
    spec_cache: dict | None = None,
) -> dict[str, Any]:
    """Classify a victim trace's receiver ``family``, IO ``vdd_v``, and realistic margins."""
    if comp_by_ref is None:
        comp_by_ref = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
    net_pads = (
        pads_by_net.get(net, []) if pads_by_net is not None else list(board.pads_on_net(net))
    )
    attached_refs = sorted({p.refdes for p in net_pads if p.refdes})
    vdd_v, vdd_src, vdd_conf, vdd_basis = _infer_victim_rail_vdd(
        board,
        net,
        rail_voltages=rail_voltages,
        pads_by_ref=pads_by_ref,
        pads_by_net=pads_by_net,
    )

    # Check catalog sensitive victims attached to this net.
    victim_match = None
    for ref in attached_refs:
        comp = comp_by_ref.get(ref)
        if comp is None:
            continue
        if spec_cache is None:
            vm = lookup_victim_spec(component=comp)
        else:
            if ref not in spec_cache:
                spec_cache[ref] = lookup_victim_spec(component=comp)
            vm = spec_cache[ref]
        if vm is not None and vm.category in {
            "analog_adc_dac",
            "opamp_vref",
            "audio",
            "rf_wireless",
        }:
            victim_match = (ref, vm)
            break

    # Check series termination resistors (10..100 Ohm) or pull-up resistors (1k..100k to power).
    has_series_r = False
    has_pullup_r = False
    for ref in attached_refs:
        if not ref.upper().startswith("R"):
            continue
        comp = comp_by_ref.get(ref)
        if comp is None:
            continue
        ohm = resistance(comp.value)
        if ohm is None:
            continue
        r_pads = (
            pads_by_ref.get(ref, [])
            if pads_by_ref is not None
            else [p for p in board.pads if p.refdes == ref]
        )
        other_nets = {p.net for p in r_pads if p.net and p.net != net}
        if len(other_nets) == 1:
            other_net = next(iter(other_nets))
            if (
                (is_power_net_name(other_net) or is_power_or_supply_net(other_net))
                and 500 <= ohm <= 200e3
            ):
                has_pullup_r = True
            elif (
                not is_ground_net_name(other_net)
                and not is_power_net_name(other_net)
                and 10.0 <= ohm <= 120.0
            ):
                has_series_r = True

    family = "cmos"
    fam_src = "heuristic_default"
    fam_conf = "low"
    fam_basis = f"Default CMOS receiver on {vdd_v:g} V rail"

    if _ANALOG_NET_RE.search(net) or victim_match is not None:
        family = "analog"
        if victim_match is not None:
            vref, vm = victim_match
            fam_src = "datasheet_catalog"
            fam_conf = vm.confidence
            fam_basis = f"Analog victim {vref} ({vm.canonical_name}, {vm.datasheet_ref})"
        else:
            fam_src = "power_tree_derived"
            fam_conf = "medium"
            fam_basis = f"Analog/reference net name ({net})"
    elif _LVDS_DIFF_NET_RE.search(net):
        family = "lvds"
        fam_src = "interface_profile"
        fam_conf = "medium"
        fam_basis = f"Differential/LVDS net naming ({net})"
    elif _OPEN_DRAIN_NET_RE.search(net) or has_pullup_r:
        family = "open_drain"
        fam_src = "power_tree_derived"
        fam_conf = "medium"
        fam_basis = (
            f"Pull-up resistor detected on {net}"
            if has_pullup_r
            else f"Open-drain bus/control net ({net})"
        )
    elif has_series_r:
        family = "series"
        fam_src = "power_tree_derived"
        fam_conf = "medium"
        fam_basis = f"Series damping resistor (10-120 ohm) detected on {net}"
    elif vdd_src == "power_tree_derived":
        fam_src = "power_tree_derived"
        fam_conf = vdd_conf
        fam_basis = f"CMOS logic receiver; {vdd_basis}"

    if family == "analog":
        margin_mv = 5.0 if victim_match is not None else 10.0
        high_mv = low_mv = margin_mv
        m_basis = (
            f"Precision analog victim budget (±{margin_mv:g} mV)"
            if victim_match is not None
            else "General analog sensitivity budget (±10 mV)"
        )
    elif family == "lvds":
        high_mv = low_mv = 100.0
        m_basis = "Differential/LVDS receiver threshold margin (±100 mV)"
    elif family == "open_drain":
        high_mv = round(0.25 * vdd_v * 1000.0, 1)
        low_mv = round(0.15 * vdd_v * 1000.0, 1)
        m_basis = f"Open-drain margins on {vdd_v:g} V rail (high=25% Vdd, low=15% Vdd)"
    else:
        high_mv = low_mv = round(0.2 * vdd_v * 1000.0, 1)
        m_basis = f"CMOS noise margin 0.2 * {vdd_v:g} V = {high_mv:g} mV ({vdd_basis})"

    overall_src = fam_src if fam_src != "heuristic_default" else vdd_src
    overall_conf = fam_conf if fam_src != "heuristic_default" else vdd_conf
    overall_basis = fam_basis if fam_src != "heuristic_default" else vdd_basis
    f_prov = {
        "family": make_provenance(family, fam_src, fam_conf, fam_basis),
        "vdd_v": make_provenance(vdd_v, vdd_src, vdd_conf, vdd_basis),
        "high_margin_mv": make_provenance(high_mv, overall_src, overall_conf, m_basis),
        "low_margin_mv": make_provenance(low_mv, overall_src, overall_conf, m_basis),
    }
    return {
        "net": net,
        "family": family,
        "vdd_v": vdd_v,
        "high_margin_mv": high_mv,
        "low_margin_mv": low_mv,
        "source": overall_src,
        "confidence": overall_conf,
        "basis": overall_basis,
        "field_provenance": f_prov,
    }


class _NoiseIndex:
    """Board geometry shared only within one autofill/solve request."""

    def __init__(self, board):
        self.board = board
        self.z = board_layer_z_positions_mm(board)
        self.sources = {}
        self.distances = {}
        self.signals = None
        self.components = {c.refdes: c for c in board.components if c.refdes and not c.dnp}
        self.by_ref = {}
        self.by_net = {}
        self.specs = {}
        for pad in board.pads:
            if pad.refdes:
                self.by_ref.setdefault(pad.refdes, []).append(pad)
            if pad.net:
                self.by_net.setdefault(pad.net, []).append(pad)

    def classify(self, net, voltages):
        return classify_victim_receiver(
            self.board,
            net,
            rail_voltages=voltages,
            comp_by_ref=self.components,
            pads_by_ref=self.by_ref,
            pads_by_net=self.by_net,
            spec_cache=self.specs,
        )

    def lines(self, net):
        if net not in self.sources:
            lines = [
                (LineString([t.start_mm, t.end_mm]), self.z[t.layer], t.width_mm)
                for t in self.board.traces_on_net(net)
            ]
            for p in self.board.polygons:
                if p.net == net:
                    geom = to_polygon_geom(p)
                    lines.append((geom, self.z[p.layer], max(0.01, np.sqrt(geom.area))))
            self.sources[net] = lines
        return self.sources[net]

    def nearest(self, net):
        # Z is constant within a layer. Its nearest planar feature therefore
        # suffices for the exact 3-D minimum, including polygons with holes.
        if self.signals is None:
            self.signals = [
                t
                for t in self.board.traces
                if not is_ground_net_name(t.net) and not is_power_net_name(t.net)
            ]
            self.paths = (
                linestrings([(t.start_mm, t.end_mm) for t in self.signals]) if self.signals else ()
            )
            self.heights = np.array([self.z[t.layer] for t in self.signals])
        if net not in self.distances:
            best = np.full(len(self.signals), np.inf)
            layers = {}
            for geom, level, _ in self.lines(net):
                layers.setdefault(level, []).append(geom)
            if self.signals:
                for level, shapes in layers.items():
                    check_solver_cancelled()
                    pairs, planar = STRtree(shapes).query_nearest(
                        self.paths, return_distance=True, all_matches=False
                    )
                    rows = pairs[0]
                    best[rows] = np.minimum(
                        best[rows], np.hypot(planar, self.heights[rows] - level)
                    )
            self.distances[net] = best
        return zip(self.signals, self.paths, self.distances[net], strict=True)


def suggest_victim_receivers(
    board,
    switch_nets: list[str] | tuple[str, ...] | None = None,
    *,
    scan_radius_mm: float = 25.0,
    top_k: int = 5,
    supply_nets: tuple[str, ...] | list[str] | set[str] = (),
    rail_voltages: dict[str, float] | None = None,
    _index=None,
) -> list[dict[str, Any]]:
    """Return pre-classified sensitive victim receiver candidates for the PI secondary panel."""
    index = _index or _NoiseIndex(board)
    supplies = set(supply_nets or ())
    sw_list = [n for n in (switch_nets or ()) if n]
    ranked_nets: list[str] = []

    if sw_list:
        scores: dict[str, float] = {}
        for sw_net in sw_list:
            if not index.lines(sw_net):
                continue
            dummy_src = Switcher(net=sw_net)
            _, net_scores = _scan(index, dummy_src, scan_radius_mm, supplies)
            for vnet, sc in net_scores.items():
                scores[vnet] = max(scores.get(vnet, 0.0), float(sc))
        ranked_nets = sorted(scores, key=scores.get, reverse=True)

    if not ranked_nets:
        # Fallback: rank routed non-power/non-ground signal nets prioritizing sensitive families.
        routed_nets = sorted(
            {
                t.net
                for t in board.traces
                if t.net
                and t.net not in supplies
                and t.net not in sw_list
                and not is_ground_net_name(t.net)
                and not is_power_net_name(t.net)
            }
        )
        priority_rank = {"analog": 0, "lvds": 1, "open_drain": 2, "series": 3, "cmos": 4}
        classified_all = [index.classify(vnet, rail_voltages) for vnet in routed_nets]
        classified_all.sort(
            key=lambda item: (
                priority_rank.get(item["family"], 9),
                item["high_margin_mv"],
                item["net"],
            )
        )
        return classified_all[: max(0, int(top_k))]

    return [index.classify(vnet, rail_voltages) for vnet in ranked_nets[: max(0, int(top_k))]]


def spectrum(src, harmonics):
    if (
        src.topology not in ("buck", "boost", "buck_boost")
        or not 1 <= src.phases <= 128
        or min(
            src.rise_ns,
            src.fall_ns,
            src.inductance_h,
            src.frequency_hz,
            src.loop_nh,
            src.vin_v,
            src.vout_v,
        )
        <= 0
    ):
        raise ValueError("Invalid switcher parameters")
    buck = src.topology == "buck"
    buck_boost = src.topology == "buck_boost"
    if buck:
        duty = src.vout_v / src.vin_v
    elif buck_boost:
        duty = src.vout_v / (src.vin_v + src.vout_v)
    else:
        duty = 1 - src.vin_v / src.vout_v
    if not 0 < duty < 1:
        raise ValueError("Check buck/boost conversion ratio")
    n = np.arange(1, harmonics + 1)
    f = n * src.frequency_hz
    s = 2j * np.pi * f
    interleave = np.where(n % src.phases == 0, src.phases, 0)
    shift = np.exp(-2j * np.pi * n * duty)
    dv = (src.vin_v + src.vout_v) if buck_boost else max(src.vin_v, src.vout_v)
    cap = (src.coss_pf + src.copper_pf) * 1e-12
    inductance = src.loop_nh * 1e-9
    if cap <= 0:
        raise ValueError("Need positive switch node capacitance")
    omega = 1 / np.sqrt(inductance * cap)
    damping = src.loop_ohm * 0.5 * np.sqrt(cap / inductance)
    current = src.current_a / src.phases / (1 if buck else 1 - duty)
    ripple = (
        (src.vin_v - src.vout_v if buck else src.vin_v) * duty / src.frequency_hz / src.inductance_h
    )
    soft = abs(current + ripple / 2) * src.dead_ns * 1e-9 >= cap * dv
    rr = 2 * src.qrr_nc / src.rise_ns

    def edge(ns, zeta):
        duration = ns * 1e-9
        return (
            np.sinc(f * duration)
            * np.exp(-s * duration / 2)
            / (1 + 2 * zeta * s / omega + (s / omega) ** 2)
        )

    hard = edge(src.rise_ns, max(0.12, damping))
    falling = edge(src.fall_ns, max(0.9 if soft else 0.12, damping))
    pulse = 2 * src.frequency_hz * (hard - shift * falling) / s
    voltage = dv * pulse + 2 * src.frequency_hz * inductance * rr * hard
    hot = current * pulse + 2 * src.frequency_hz * src.qrr_nc * 1e-9 * hard
    coil = 2 * ripple * src.frequency_hz**2 * (1 - shift) / (s * s * duty * (1 - duty))
    return (
        f,
        voltage * interleave,
        hot * interleave,
        coil * interleave,
        dict(
            zvs_fall=soft,
            recovery_peak_a=rr,
            ring_hz=omega / (2 * np.pi),
            hard_damping=max(0.12, damping),
            fall_damping=max(0.9 if soft else 0.12, damping),
            loop_nh=src.loop_nh,
            loop_ohm=src.loop_ohm,
        ),
    )


def _flow(board, grid, net, start, end, start_pin=None, end_pin=None):
    mesh = grid.copper(net)
    ports = {
        i: _contact(mesh, net, terminals(board, net, ref, [pin] if pin else ()))
        for i, (ref, pin) in enumerate(((start, start_pin), (end, end_pin)))
    }
    if ports[0].island != ports[1].island:
        raise ValueError(f"DISCONNECTED hot loop on {net}")
    block = _CopperBlock(mesh, ports, {0}, {ports[0].island}, 1, "spsolve")
    amps = np.array([1.0, -1.0])
    block.reduce(np.full(mesh.copper_mask.shape, 25.0), amps[:, None])
    field = block.recover(np.full(mesh.copper_mask.shape, 25.0), amps, {}, 0, False, [])
    u, v = block.model.all_u, block.model.all_v
    values = field.node_voltage_v
    if values is None:
        values = mesh.node_values(field.voltage_v)
    currents = (values[u] - values[v]) * np.concatenate(block.conductances[1:4])
    level, y, x = mesh.copper_coords.T
    xyz = (
        np.column_stack(
            [mesh.x_coords_mm[x], mesh.y_coords_mm[y], np.array(mesh.layer_z_mm)[level]]
        )
        * 0.001
    )
    # Different cut-cell pieces can share the same raster location. Keep their
    # individual voltages, omitting only zero-length magnetic filaments.
    keep = np.flatnonzero((abs(currents) > 1e-5) & np.any(xyz[u] != xyz[v], axis=1))
    return xyz[u[keep]], xyz[v[keep]], currents[keep], field.joule_power_w, field.voltage_v


def _strip_edges(board, legs):
    """Replay the geometry from the board, not arbitrary XYZ stored in an old YAML."""
    from eprjphys.core.copper_paths import CopperPaths

    refs = {}
    for leg in legs:
        refs.setdefault(leg["net"], set()).update((leg["start"], leg["end"]))
    graphs = {net: CopperPaths(board, net, items) for net, items in refs.items()}
    edges = {}
    for leg in legs:
        graph = graphs[leg["net"]]
        now = graph.route(leg["start"], leg["end"])
        if (
            not now
            or any(leg.get(k) != now[k] for k in ("start_pin", "end_pin"))
            or not np.isclose(now["length_mm"], leg.get("length_mm", 0), atol=1e-5)
        ):
            raise ValueError("DISCONNECTED or stale hot loop. Regenerate the intent draft.")
        weight = float(leg.get("weight", 1.0))
        if not np.isfinite(weight) or weight <= 0:
            raise ValueError("Invalid automatic hot loop weight")
        nodes = now["path_mm"]
        for p, q, w in zip(nodes[:-1], nodes[1:], now["widths_mm"], strict=True):
            a, b = sorted((tuple(p), tuple(q)))
            key = (leg["net"], a, b)
            amps = edges.get(key, (0, 0))[0] + (weight if tuple(p) == a else -weight)
            edges[key] = (amps, w)
    # Shared sections carry the sum, not the sum of squared branch currents.
    z = board_layer_z_positions_mm(board)
    t = {c.name: c.thickness_m or NOMINAL_1OZ_COPPER_M for c in board.copper_layers()}
    start, end, current, widths = [], [], [], []
    resistance = 0.0
    for (_, p, q), (amps, w) in edges.items():
        a = np.array([*p[:2], z[p[2]]]) * 1e-3
        b = np.array([*q[:2], z[q[2]]]) * 1e-3
        length = np.linalg.norm(b - a)
        thick = t[p[2]] if p[2] == q[2] else NOMINAL_1OZ_COPPER_M
        resistance += CU_RHO_20C * length / (thick * w * 1e-3) * amps**2
        # Subdivide long straight runs before the midpoint Neumann quadrature.
        count = max(1, int(np.ceil(length / 0.5e-3)))
        if count + len(start) > 6000:
            raise ValueError("Automatic hot loop exceeds local routing limits")
        points = np.linspace(a, b, count + 1)
        start.extend(points[:-1])
        end.extend(points[1:])
        current.extend([amps] * count)
        widths.extend([w * 1e-3] * count)
    return (np.asarray(start), np.asarray(end), np.asarray(current)), widths, resistance


def _parallel_bars(board, legs, plane, bar_paths=None):
    """Integrate uniform, unbranched traces exactly, independent of grid pitch.

    Keep the distributed solve for R, shared ground voltage and local fields.
    Any alternative current path, bend or width change needs the mesh for L too.
    """
    z = board_layer_z_positions_mm(board)
    thickness = {
        layer.name: layer.thickness_m or NOMINAL_1OZ_COPPER_M for layer in board.copper_layers()
    }
    bars = []
    seen = set()
    for leg in legs:
        if "path_mm" in leg:
            # The caller supplied a directed path which can differ from
            # the trace centre line. Keep its own segments and widths.
            return None
        net = leg["net"]
        traces = board.traces_on_net(net)
        if not traces or net in seen or any(v.net == net for v in board.vias):
            return None
        seen.add(net)
        layer, width = traces[0].layer, traces[0].width_mm
        if any(t.layer != layer or t.width_mm != width for t in traces) or any(
            p.net == net and p.layer == layer for p in board.polygons
        ):
            return None
        pads = [p for p in board.pads if p.net == net and p.layer == layer]
        if len(pads) != 2 or any(p.drill_mm > 0 for p in pads):
            return None
        if pads[0].refdes != leg["start"]:
            pads.reverse()
        if pads[0].refdes != leg["start"] or pads[1].refdes != leg["end"]:
            return None
        a, b = (np.array([pad.x_mm, pad.y_mm]) for pad in pads)
        length = np.linalg.norm(b - a)
        if length <= 0 or width <= 0:
            return None
        if not bars:
            axis = (b - a) / length
        direction = (b - a) @ axis
        if not np.isclose(abs(direction), length, rtol=1e-10, atol=1e-10):
            return None
        # Check the actual copper union, including coincident ends and gaps.
        path = union_all([LineString([t.start_mm, t.end_mm]) for t in traces])
        if not path.equals(LineString([a, b])):
            return None
        start = a if direction > 0 else b
        dims = (length * 1e-3, width * 1e-3, thickness[layer])
        amps = np.sign(direction) * leg.get("weight", 1.0)
        bars.append((start * 1e-3, z[layer] * 1e-3, dims, amps))

    free = correction = 0.0
    for i, (a, za, dims, current) in enumerate(bars):
        if bar_paths is not None:
            bar_paths.append((np.r_[a, za], np.r_[a + dims[0] * axis, za], current, dims[1:]))
        free += current**2 * rectangular_self_h(*dims)
        if plane is not None:
            depth = 2 * abs(za - plane.surface_m(za))
            correction -= current**2 * rectangular_mutual_h(*dims, *dims, 0, 0, depth)
        for b, zb, other, other_current in bars[:i]:
            offset = (b - a) @ axis
            side = np.linalg.norm(b - a - offset * axis)
            weight = 2 * current * other_current
            free += weight * rectangular_mutual_h(*dims, *other, offset, side, abs(za - zb))
            if plane is not None:
                depth = abs(za + zb - 2 * plane.surface_m(za))
                correction -= weight * rectangular_mutual_h(*dims, *other, offset, side, depth)
    return free, correction


def hot_loop(board, grid, src, *, planes=None, diagnostics=None, bar_paths=None):
    # Explicit historical {net,start,end,weight} legs keep their distributed mesh flow.
    paths = []
    widths = []
    resistance = 0
    shared = None
    routed = [leg for leg in src.hot_loops if "path_mm" in leg]
    if routed:
        strip, widths, resistance = _strip_edges(board, routed)
        paths.append(strip)
    for leg in src.hot_loops:
        weight = leg.get("weight", 1.0)
        ground = (
            leg.get("return_path")
            or is_ground_net_name(leg["net"])
            or (leg["net"] in board.nets and board.nets[leg["net"]].is_ground)
        )
        if "path_mm" in leg and not ground:
            continue
        try:
            a, b, amps, r, field_v = _flow(
                board,
                grid,
                leg["net"],
                leg["start"],
                leg["end"],
                leg.get("start_pin"),
                leg.get("end_pin"),
            )
        except ValueError as exc:
            if "path_mm" not in leg or not any(
                s in str(exc).lower() for s in ("disconnect", "overlap", "no copper")
            ):
                raise
            # The coarse DC return grid cannot always resolve a narrow trace. Keep
            # the independently traced magnetic path, never a partial ground field.
            shared = None
            if len(routed) == len(src.hot_loops):
                break
            continue
        if "path_mm" not in leg:
            paths.append((a, b, amps * weight))
            widths.extend([grid.dx_mm * 0.001] * len(a))
            resistance += r * weight**2
        if ground:
            shared = weight * field_v if shared is None else shared + weight * field_v
    if not paths:
        return None, None
    a, b, amps = (np.concatenate(v) for v in zip(*paths, strict=True))
    if not len(a):
        raise ValueError("No resolved current-carrying edges in hot loop")
    if len(a) > 6000:
        raise ValueError("Hot loop too large. Increase dx_mm")
    if planes is None:
        planes = _ground_planes(board, board_layer_z_positions_mm(board))
    plane = _loop_reference(planes, a, b, widths) if src.plane_images else None
    plane_z = plane.surface_m(a[0, 2]) if plane is not None else None
    bars = _parallel_bars(board, src.hot_loops, plane, bar_paths)
    if bars:
        partial, correction = bars
    else:
        z = board_layer_z_positions_mm(board)
        thickness = {
            z[c.name] * 1e-3: c.thickness_m or NOMINAL_1OZ_COPPER_M for c in board.copper_layers()
        }
        partial, correction = _mesh_inductance(a, b, amps, widths, plane_z, thickness)
    if diagnostics is not None:
        diagnostics.update(
            loop_model="rectangular_bars" if bars else "distributed_mesh",
            loop_free_space_nh=float(partial * 1e9),
            loop_image_nh=float(correction * 1e9),
            loop_reference_layer=plane.layer if plane is not None else None,
            loop_reference_z_mm=float(plane_z * 1e3) if plane_z is not None else None,
        )
    src.loop_nh = max(0.001, float(partial + correction) * 1e9)
    src.loop_ohm = float(resistance)
    return (a, b, amps), shared


def _mesh_inductance(a, b, amps, widths, plane_z, thickness):
    """Blocked Neumann quadrature, with finite strip self terms."""
    mid = (a + b) * 0.5
    vectors = (b - a) * amps[:, None]
    length = np.linalg.norm(b - a, axis=1)
    correction = 0.0
    if plane_z is not None:
        image = mirror_z(mid, plane_z)
        image_vectors = vectors * [-1, -1, 1]
    dims = [
        (max(round(d, 10), 1e-10), w, thickness.get(level, NOMINAL_1OZ_COPPER_M))
        for d, w, level in zip(length, widths, mid[:, 2], strict=True)
    ]
    self_l = np.array([rectangular_self_h(*size) for size in dims])
    partial = self_l @ amps**2
    for i in range(0, len(a), 256):
        sub = slice(i, i + 256)
        dist = cdist(mid[sub], mid)
        kernel = np.divide(1e-7, dist, out=np.zeros_like(dist), where=dist > 0)
        partial += np.sum((vectors[sub] @ vectors.T) * kernel)
        if plane_z is not None:
            correction += 1e-7 * np.sum((vectors[sub] @ image_vectors.T) / cdist(mid[sub], image))
    if plane_z is not None:
        # Replace the midpoint self-image by a finite strip integral. In
        # particular, a coarse cell above a thin dielectric must not yield L < 0.
        for j in np.flatnonzero(a[:, 2] == b[:, 2]):
            depth = 2 * abs(mid[j, 2] - plane_z)
            exact = rectangular_mutual_h(*dims[j], *dims[j], 0, 0, depth)
            correction += (1e-7 * length[j] ** 2 / depth - exact) * amps[j] ** 2
    return partial, correction


def _xyz(t, z):
    return np.array([[*t.start_mm, z[t.layer]], [*t.end_mm, z[t.layer]]]) * 0.001


def _scan(index, src, radius, supplies=()):
    ranking = {}
    supplies = set(supplies)
    for t, line, distance in index.nearest(src.net):
        if t.net == src.net or t.net in supplies:
            continue
        if distance <= radius:
            d = max(distance, t.width_mm)
            # Image-plane potential coefficient, normalized by wire self-potential.
            estimate = np.log1p((0.4 / d) ** 2) / np.log1p((0.8 / t.width_mm) ** 2)
            ranking[t.net] = (
                ranking.get(t.net, 0)
                + line.length * estimate * max(src.vin_v, src.vout_v) / src.rise_ns
            )
    return sorted(ranking, key=ranking.get, reverse=True), ranking


def _section_geometry(board, t, lines, z, opt, planes):
    victim = LineString([t.start_mm, t.end_mm])
    geom, level, width = min(
        lines, key=lambda e: np.hypot(e[0].distance(victim), z[t.layer] - e[1])
    )
    d = np.hypot(geom.distance(victim), z[t.layer] - level)
    gap = max(0.01, d - (width + t.width_mm) / 2)
    candidates = [p for p in planes if p.layer != t.layer]
    victim_strip = victim.buffer(t.width_mm / 2, cap_style="flat")
    nearby = [p for p in candidates if p.copper.covers(victim_strip)]
    ref = min(nearby or candidates, key=lambda p: abs(p.z_mm - z[t.layer]), default=None)
    thicknesses = {
        layer.name: layer.thickness_m or NOMINAL_1OZ_COPPER_M for layer in board.copper_layers()
    }
    thick = thicknesses[t.layer]

    def dielectric_height(p):
        return abs(z[t.layer] - p.z_mm) - (thick + p.thickness_m) * 500

    h = dielectric_height(ref) if ref else opt.get("height_mm", 0.2)
    er = np.mean(
        [entry.permittivity or 4.2 for entry in board.stackup if entry.kind == "dielectric"]
        or [4.2]
    )
    mask = (
        sum(entry.thickness_m * 1e3 for entry in board.stackup if entry.kind == "solder_mask") / 2
    )
    opposite = [
        dielectric_height(p)
        for p in nearby
        if (z[p.layer] - z[t.layer]) * (z[ref.layer] - z[t.layer]) < 0
    ]
    upper = round(min(opposite), 5) if opposite else None
    key = (round(t.width_mm, 5), round(h, 5), er, round(gap, 3), round(width, 4), mask, upper)
    return key, victim, victim_strip, geom, level, width, nearby, ref, thicknesses, h


def _solve_section(key):
    check_solver_cancelled()
    return cross_section(*key)


def _line_params(
    board,
    t,
    lines,
    z,
    src,
    s,
    flow,
    shared,
    grid,
    opt,
    planes,
    bars=(),
    *,
    geometry=None,
    sections=None,
):
    a, b = _xyz(t, z)
    length = np.linalg.norm(b - a)
    middle = (a + b) / 2
    key, victim, victim_strip, geom, level, width, nearby, ref, thicknesses, h = (
        geometry or _section_geometry(board, t, lines, z, opt, planes)
    )
    thick = thicknesses[t.layer]
    cs = sections[key] if sections is not None else _solve_section(key)
    freq = s.imag / (2 * np.pi)
    gamma, transmission = shielding(
        freq, ref.thickness_m if ref else NOMINAL_1OZ_COPPER_M, h * 0.001
    )
    source_strip = (
        geom.buffer(width / 2, cap_style="flat") if geom.geom_type == "LineString" else geom
    )
    between = any(
        min(level, z[t.layer]) < p.z_mm < max(level, z[t.layer])
        and p.copper.covers(source_strip.union(victim_strip).convex_hull)
        for p in nearby
    )
    cm = cs["cm_f_per_m"] * length * (0 if between else 1)
    if flow is None or bars:
        segments = bars or [
            (*_xyz(tr, z), 1.0, (tr.width_mm * 1e-3, thicknesses[tr.layer]))
            for tr in board.traces_on_net(src.net)
        ]
        support = [
            LineString(np.array([c[:2], e[:2]]) * 1e3).buffer(size[0] * 500, cap_style="flat")
            for c, e, _, size in segments
        ]
        footprint = union_all([victim_strip, *support]).convex_hull
    else:
        segments = ((c, e, w, None) for c, e, w in zip(*flow, strict=True))
        hull = MultiPoint(np.vstack(flow[:2])[:, :2] * 1e3).convex_hull
        footprint = hull.buffer(grid.dx_mm / 2).union(victim_strip).convex_hull
    # Capacitive coupling follows SW. Magnetic coupling follows the hot loop,
    # which may live on a different pair of layers entirely.
    use_image = src.plane_images and bool(nearby) and ref.copper.covers(footprint)
    if use_image:
        plane_z = ref.surface_m(a[2])
        if flow is not None:
            side = (np.vstack(flow[:2])[:, 2] - ref.z_mm * 1e-3) * (a[2] - plane_z)
            # A mesh crossing or using the plane already has a return
            # current. Never add an image to just half of that circuit.
            use_image = np.all(side > 0) or np.all(side < 0)
    w_v, h_v, _, gap_v, w_a, _, upper_v = key
    mutual = image = transmitted = 0.0
    # In a uniform two-plane TEM section L = mu0*eps0*C_vac^-1.
    # Use the same conductors and return planes as the capacitive solution;
    # a free-space PEEC mutual paired with a stripline Cm invents FEXT.
    use_2d_lm = (
        upper_v is not None and use_image and not between and flow is None
        and not bars and length > 0 and geom.geom_type == "LineString"
        and any(
            (z[p.layer] - z[t.layer]) * (z[ref.layer] - z[t.layer]) < 0
            and p.copper.covers(footprint)
            for p in nearby
        )
    )
    if use_2d_lm:
        axis = (b - a) / length
        signed_overlap = total_overlap = 0.0
        for tr in board.traces_on_net(src.net):
            c, e = _xyz(tr, z)
            delta = e - c
            other = float(np.linalg.norm(delta))
            if not other:
                continue
            offset_mm = 1e3 * np.linalg.norm(np.cross(axis, c - a))
            expected_mm = (w_v + w_a) / 2 + gap_v
            if (
                tr.layer != t.layer or abs(tr.width_mm - w_a) > 1e-4
                or np.linalg.norm(np.cross(axis, delta / other)) > 1e-8
                or abs(offset_mm - expected_mm) > 6e-4
            ):
                use_2d_lm = False
                break
            left, right = sorted((float((c - a) @ axis), float((e - a) @ axis)))
            overlap = max(0.0, min(length, right) - max(0.0, left))
            signed_overlap += math.copysign(overlap, axis @ delta)
            total_overlap += overlap
        use_2d_lm = use_2d_lm and 0 < total_overlap <= length * (1 + 1e-8)
        if use_2d_lm:
            vac = cross_section(w_v, h_v, 1.0, gap_v, w_a, 0.0, upper_v)
            other_vac = cross_section(w_a, h_v, 1.0, gap_v, w_v, 0.0, upper_v)
            det = vac["c_f_per_m"] * other_vac["c_f_per_m"] - vac["cm_f_per_m"] ** 2
            use_2d_lm = det > 0
            if use_2d_lm:
                lm = MU * EPS * vac["cm_f_per_m"] / det
                magnetic = np.full(freq.shape, signed_overlap * lm, dtype=complex)
                cm = cs["cm_f_per_m"] * total_overlap
    if not use_2d_lm:
        opp_planes = (
            [
                p
                for p in nearby
                if (z[p.layer] - z[t.layer]) * (z[ref.layer] - z[t.layer]) < 0
                and p.copper.covers(footprint)
            ]
            if use_image
            else []
        )
        opp_ref = min(opp_planes, key=lambda p: abs(p.z_mm - z[t.layer]), default=None)
        for c, e, weight, size in segments:
            # With no specified loop the switching net can have traces on
            # both sides. The closest electric source cannot classify all of them.
            side_product = (c[2] - ref.z_mm * 1e-3) * (a[2] - plane_z) if use_image else 0
            if (
                size is not None
                and length > 0
                and np.linalg.norm(e - c) > 0
                and np.linalg.norm(np.cross(b - a, e - c)) < 1e-18
            ):
                axis = (b - a) / length
                other = np.linalg.norm(e - c)
                offset = min((c - a) @ axis, (e - a) @ axis)
                side = abs(np.cross(axis, c - a)[2])
                args = length, t.width_mm * 1e-3, thick, other, *size, offset, side
                scale = weight * np.sign(axis @ (e - c))
                direct = scale * rectangular_mutual_h(*args, abs(c[2] - a[2]))
                if side_product > 0:
                    if opp_ref is not None:
                        z_opp = opp_ref.surface_m(a[2])
                        z_bot, z_top = sorted((plane_z, z_opp))
                        if z_bot < c[2] < z_top and z_bot < a[2] < z_top:
                            h_cav = z_top - z_bot
                            k_pairs = 16
                            pos_z = (
                                [
                                    z_src + 2 * m * h_cav
                                    for m in range(1, k_pairs + 1)
                                    for z_src in (c[2],)
                                ]
                                + [c[2] - 2 * m * h_cav for m in range(1, k_pairs + 1)]
                            )
                            neg_z = (
                                [2 * z_bot - c[2] - 2 * m * h_cav for m in range(0, k_pairs + 1)]
                                + [2 * z_top - c[2] + 2 * m * h_cav for m in range(0, k_pairs)]
                            )
                            img_sum = sum(
                                rectangular_mutual_h(*args, abs(zp - a[2])) for zp in neg_z
                            ) - sum(
                                rectangular_mutual_h(*args, abs(zp - a[2])) for zp in pos_z
                            )
                            image += scale * img_sum
                        else:
                            image += scale * rectangular_mutual_h(
                                *args, abs(c[2] + a[2] - 2 * plane_z)
                            )
                    else:
                        image += scale * rectangular_mutual_h(*args, abs(c[2] + a[2] - 2 * plane_z))
            else:
                direct = weight * mutual_h(a, b, c, e, t.width_mm * 0.00025)
                if side_product > 0:
                    ci, ei = mirror_z([c, e], plane_z)
                    image += weight * mutual_h(a, b, ci, ei, t.width_mm * 0.00025)
            if side_product < 0:
                transmitted += direct
            else:
                mutual += direct
        magnetic = mutual - image * gamma + transmitted * transmission
    dipole = 0
    if src.coil_mm:
        axis = np.asarray(src.winding_axis, float)
        axis /= np.linalg.norm(axis)
        r = middle - np.asarray(src.coil_mm) * 0.001
        moment = (
            src.turns * np.pi * (src.coil_radius_mm * 0.001) ** 2 * (0.08 if src.shielded else 1.0)
        )
        dipole = (
            1e-7
            * moment
            * np.cross(axis, r)
            @ (b - a)
            / max(np.linalg.norm(r), src.coil_radius_mm * 0.001) ** 3
        )
    common = src.shared_ohm
    if shared is not None:

        def sample(pt):
            iy = np.argmin(abs(grid.y_coords_mm - pt[1]))
            ix = np.argmin(abs(grid.x_coords_mm - pt[0]))
            return np.nan_to_num(shared[:, iy, ix]).sum()

        common = sample(t.start_mm) - sample(t.end_mm)
    skin = np.sqrt(2 * CU_RHO_20C / (MU * s.imag))
    resistance = CU_RHO_20C * length / (t.width_mm * 0.001 * np.minimum(2 * skin, thick))
    detour = 0
    if ref:
        # A split near either end of a long trace is missed by a midpoint test.
        gap_segments = victim.difference(ref.copper)
        detour = (
            opt.get("split_nh", 1.0)
            * 1e-9
            * sum(span.length > 1e-6 for span in getattr(gap_segments, "geoms", [gap_segments]))
        )
    series = resistance + s * (cs["l_h_per_m"] * length + detour)
    shunt = cs["c_f_per_m"] * length * (s + s.imag * opt.get("loss_tangent", 0.015))
    gamma_l = np.sqrt(series * shunt)
    yc = np.sqrt(shunt / series)
    return yc / np.tanh(gamma_l), yc / np.sinh(gamma_l), cm, magnetic, dipole, common, length


def _near_field(board, src, voltage, current, z, flow, height, plane_z_mm=None):
    traces = board.traces_on_net(src.net)
    segments = [(*_xyz(t, z), 1) for t in traces] if flow is None else list(zip(*flow, strict=True))
    if height <= 0:
        raise ValueError("Field height must be positive")
    patches = [(to_polygon_geom(p), z[p.layer]) for p in board.polygons if p.net == src.net]
    coords = [_xyz(t, z) for t in traces]
    coords.extend(
        np.array([[x0, y0, depth], [x1, y1, depth]]) * 0.001
        for g, depth in patches
        for x0, y0, x1, y1 in [g.bounds]
    )
    points = np.vstack(coords)
    low = points.min(axis=0) - 0.005
    high = points.max(axis=0) + 0.005
    x, y = np.linspace(low[0], high[0], 32), np.linspace(low[1], high[1], 24)
    xx, yy = np.meshgrid(x, y)
    obs = np.stack([xx, yy, np.full_like(xx, -height * 0.001)], axis=2)
    magnetic = np.zeros_like(obs)
    electric = np.zeros_like(obs)
    if plane_z_mm is not None and segments:
        plane_z = plane_z_mm * 1e-3
        if (obs[0, 0, 2] - plane_z) * (segments[0][0][2] - plane_z) > 0:
            segments += [(*mirror_z([a, b], plane_z), -w) for a, b, w in segments]
        else:
            segments = []
    for a, b, w in segments:
        r = obs - (a + b) / 2
        magnetic += (
            w * np.cross(b - a, r) / np.linalg.norm(r, axis=2)[:, :, None] ** 3 / (4 * np.pi)
        )
    charges = []
    for t in traces:
        a, b = _xyz(t, z)
        parts = min(128, max(1, int(np.ceil(np.linalg.norm(a - b) / max(height * 0.001, 0.0005)))))
        for k in range(parts):
            charges.append(
                (a + (b - a) * (k + 0.5) / parts, np.linalg.norm(a - b) * 100e-12 / parts)
            )
    for polygon, depth in patches:
        from shapely.ops import triangulate

        for face in triangulate(polygon):
            patch = face.intersection(polygon)
            if patch.area > 0:
                center = np.array([patch.centroid.x, patch.centroid.y, depth]) * 0.001
                charges.append((center, EPS * 4.2 * patch.area * 1e-6 / 0.0002))
    for center, capacitance in charges:
        for sign in (1, -1):
            r = obs - center - [0, 0, (1 - sign) * 0.0002]
            electric += (
                sign
                * r
                / np.linalg.norm(r, axis=2)[:, :, None] ** 3
                * capacitance
                / (4 * np.pi * EPS)
            )
    return dict(
        x_mm=(x * 1000).tolist(),
        y_mm=(y * 1000).tolist(),
        height_mm=height,
        e_v_m=(np.linalg.norm(electric, axis=2) * abs(voltage)).tolist(),
        h_a_m=(np.linalg.norm(magnetic, axis=2) * abs(current)).tolist(),
    )


def _receiver(traces, params, opt, s, voltage, hot, coil, has_field, vias, z):
    # Build a nodal multi-section line, preserving actual branches and via endpoints.
    nodes = {}
    edges = []
    for t in traces:
        edges.append(
            [
                nodes.setdefault((t.layer, *(round(v, 4) for v in pt)), len(nodes))
                for pt in (t.start_mm, t.end_mm)
            ]
        )
    count = len(nodes)
    if count > 400:
        raise ValueError("Too many receiver nodes")
    driver = opt.get("driver", 0)
    rx = opt.get("receiver", count - 1)
    if not 0 <= driver < count or not 0 <= rx < count:
        raise ValueError("Receiver and driver indices must refer to trace endpoints")
    # Two endpoints at identical XY on different layers are independent unless
    # the receiver net has a plated barrel spanning both layers.
    barrels = []
    for via in vias:
        low_z, high_z = sorted((z[via.start_layer], z[via.end_layer]))
        taps = sorted(
            (z[layer], j)
            for (layer, x, y), j in nodes.items()
            if low_z <= z[layer] <= high_z
            and np.hypot(x - via.x_mm, y - via.y_mm) <= via.pad_mm / 2 + 1e-5
        )
        for (z1, i), (z2, j) in zip(taps, taps[1:], strict=False):
            h = (z2 - z1) * 1e-3
            width = np.pi * max(via.drill_mm * 1e-3, 1e-6)
            plating = max(via.plating_m, 1e-8)
            r = CU_RHO_20C * h / (width * plating)
            inductance = rectangular_self_h(h, width, plating) if h > 0 else 0
            barrels.append((i, j, 1 / (r + 1e-8 + s * inductance)))
    neighbors = [set() for _ in nodes]
    for i, j, *_ in [*edges, *barrels]:
        neighbors[i].add(j)
        neighbors[j].add(i)
    seen = {driver}
    stack = [driver]
    while stack:
        extra = neighbors[stack.pop()] - seen
        seen.update(extra)
        stack.extend(extra)
    length = sum(p[-1] for p in params)
    if length <= 0:
        raise ValueError("Zero length receiver")
    family = opt.get("family", "cmos")
    high, low, termination = {
        "cmos": (25, 25, 1e9),
        "open_drain": (4700, 12, 1e9),
        "series": (50, 50, 1e9),
        "parallel": (25, 25, 50),
        "lvds": (50, 50, 100),
        "analog": (1e6, 1e6, 1e6),
        "undriven": (1e9, 1e9, 1e9),
    }.get(family, (None, None, None))
    if high is None:
        raise ValueError(f"Unsupported receiver family {family}")
    vdd = opt.get("vdd_v", 3.3)
    high = opt.get("high_ohm", opt.get("driver_ohm", high))
    low = opt.get("low_ohm", opt.get("driver_ohm", low))
    termination = opt.get("termination_ohm", opt.get("receiver_ohm", termination))
    input_pf = opt.get("input_pf", opt.get("receiver_pf", 3))
    if not all(np.isfinite(r) and r > 0 for r in (high, low, termination)) or not (
        np.isfinite(input_pf) and input_pf >= 0
    ):
        raise ValueError("Receiver resistances must be positive and capacitance nonnegative")
    result = dict(
        connected=rx in seen,
        termination_ohm=termination,
        input_pf=input_pf,
        high_ohm=high,
        low_ohm=low,
    )
    n = 2 ** int(np.ceil(np.log2(4 * len(s) + 1)))
    for state, drive, margin in (
        ("high", high, opt.get("voh_v", 0.9 * vdd) - opt.get("vih_v", 0.7 * vdd)),
        ("low", low, opt.get("vil_v", 0.3 * vdd) - opt.get("vol_v", 0.1 * vdd)),
    ):
        margin = opt.get(state + "_margin_mv", margin * 1000)
        if margin <= 0:
            raise ValueError("Check receiver logic thresholds")
        # State thresholds only affect peak selection, not the linear system.
        if state == "high" or low != high:
            contributions = np.zeros((len(edges), 3, len(s)), complex)
            for k in range(len(s)):
                if k % 16 == 0:
                    check_solver_cancelled()
                matrix = np.eye(count, dtype=complex) * 1e-12
                for (i, j), (y, transfer, *_) in zip(edges, params, strict=True):
                    matrix[i, i] += y[k]
                    matrix[j, j] += y[k]
                    matrix[i, j] -= transfer[k]
                    matrix[j, i] -= transfer[k]
                for i, j, y in barrels:
                    matrix[i, i] += y[k]
                    matrix[j, j] += y[k]
                    matrix[i, j] -= y[k]
                    matrix[j, i] -= y[k]
                matrix[driver, driver] += 1 / drive
                matrix[rx, rx] += 1 / termination + s[k] * input_pf * 1e-12
                adj = np.linalg.solve(matrix.T, np.eye(count)[rx])
                for m, ((i, j), (_, transfer, cm, magnetic, dipole, common, line_len)) in enumerate(
                    zip(edges, params, strict=True)
                ):
                    current_gain = (adj[i] + adj[j]) * 0.5
                    voltage_gain = (adj[j] - adj[i]) * transfer[k]
                    contributions[m, :, k] = [
                        current_gain * cm * s[k] * voltage[k],
                        -voltage_gain * s[k] * (magnetic[k] * hot[k] + dipole * coil[k]),
                        voltage_gain * common * hot[k] * (1 if has_field else line_len / length),
                    ]
        states = {}
        for key, filter_ in (("full", 1), ("scope", scope_filter(s.imag / (2 * np.pi)))):
            data = contributions * filter_ * 1000
            combined = data.sum(axis=0)
            combined = np.vstack([combined, combined.sum(axis=0)])
            waves = np.fft.irfft(np.pad(combined, ((0, 0), (1, 0))), n=n, axis=1) * n / 2
            peak = int(np.argmin(waves[-1]) if state == "high" else np.argmax(waves[-1]))
            signed = float(waves[-1, peak])
            phasor = np.exp(2j * np.pi * (np.arange(len(s)) + 1) * peak / n)
            shares = (data.sum(axis=1) @ phasor).real
            states[key] = dict(
                peak_mv=signed,
                peak_index=peak,
                margin_pct=100 * (1 - abs(signed) / margin),
                limit_mv=margin,
                segment_mv=shares.tolist(),
                waves_mv=waves.tolist(),
                spectrum_mv=abs(combined).tolist(),
            )
        result[state] = states
    return result


def solve_crosstalk(board, config, *, _index=None):
    opts = config.get("switchers", [])
    preview = not opts
    if preview:
        net = config.get("switch_net") or next(
            (t.net for t in board.traces if is_power_net_name(t.net)), None
        )
        opts = [dict(net=net)]
    output = []
    index = _index or _NoiseIndex(board)
    z = index.z
    planes = _ground_planes(board, z)
    # Bound concurrent sparse factorizations by both the CPU and RAM budget.
    executor = ParallelSweepExecutor(max_workers=6, worker_memory_mb=256, thread_threshold=2)
    sections = {}
    raw_rv = config.get("rail_voltages")
    rail_voltages = raw_rv if isinstance(raw_rv, dict) else None
    for data in opts:
        clean_data = {k: v for k, v in data.items() if k in _SWITCHER_FIELD_NAMES}
        src = Switcher(**clean_data)
        if "qrr_nc" not in data and src.topology == "buck":
            qrr_est = estimate_catch_diode_qrr_nc(board, src.net)
            if qrr_est is not None:
                src.qrr_nc = qrr_est[0]
        check_solver_cancelled()
        lines = index.lines(src.net)
        if not lines:
            raise ValueError("Switching net requires traces or copper polygons")
        ranking, scores = _scan(
            index, src, config.get("scan_radius_mm", 25), config.get("supply_nets", ())
        )
        grid = BoardDiscretization(board, config.get("dx_mm", 0.5)) if src.hot_loops else None
        diagnostics = {}
        bars = []
        flow, shared = hot_loop(
            board, grid, src, planes=planes, diagnostics=diagnostics, bar_paths=bars
        )
        harmonics = int(config.get("harmonics", 128))
        if not 1 <= harmonics <= 2048:
            raise ValueError("Harmonic count outside 1..2048")
        f, voltage, hot, coil, info = spectrum(src, harmonics)
        info.update(diagnostics)
        s = 2j * np.pi * f
        victims = []
        for net in config.get("victims") or ranking[: config.get("top_k", 3)]:
            user_opt = dict(config.get("receivers", {}).get(net, {}))
            check_solver_cancelled()
            auto_rx = index.classify(net, rail_voltages)
            opt = dict(user_opt)
            if "family" not in opt:
                opt["family"] = auto_rx["family"]
            if "vdd_v" not in opt:
                opt["vdd_v"] = auto_rx["vdd_v"]
            if (
                "high_margin_mv" not in opt
                and "voh_v" not in opt
                and "vih_v" not in opt
                and opt["family"] in {"analog", "lvds", "open_drain"}
            ):
                opt["high_margin_mv"] = auto_rx["high_margin_mv"]
            if (
                "low_margin_mv" not in opt
                and "vil_v" not in opt
                and "vol_v" not in opt
                and opt["family"] in {"analog", "lvds", "open_drain"}
            ):
                opt["low_margin_mv"] = auto_rx["low_margin_mv"]
            segments = board.traces_on_net(net)
            if not segments:
                raise ValueError(f"No traces on {net}")
            geometry = [_section_geometry(board, t, lines, z, opt, planes) for t in segments]
            # Distinct sections are independent. Keep original rounding, mesh,
            # receiver segment order and every harmonic, including cache misses.
            keys = list(dict.fromkeys(g[0] for g in geometry if g[0] not in sections))
            if keys:
                values = executor.map(_solve_section, keys, work_size=len(keys))
                sections.update(zip(keys, values, strict=True))
            params = [
                _line_params(
                    board,
                    t,
                    lines,
                    z,
                    src,
                    s,
                    flow,
                    shared,
                    grid,
                    opt,
                    planes,
                    bars,
                    geometry=g,
                    sections=sections,
                )
                for t, g in zip(segments, geometry, strict=True)
            ]
            vias = [via for via in board.vias if via.net == net]
            states = _receiver(
                segments, params, opt, s, voltage, hot, coil, shared is not None, vias, z
            )
            victims.append(
                dict(
                    net=net,
                    family=opt["family"],
                    vdd_v=float(opt["vdd_v"]),
                    receiver_classification=auto_rx,
                    segments=[
                        dict(start=t.start_mm, end=t.end_mm, layer=t.layer) for t in segments
                    ],
                    **states,
                )
            )
        idx = int(np.argmax(abs(voltage)))
        field_map = _near_field(
            board,
            src,
            voltage[idx],
            hot[idx],
            z,
            flow,
            config.get("field_height_mm", 1),
            diagnostics.get("loop_reference_z_mm"),
        )
        output.append(
            dict(
                net=src.net,
                fundamental_hz=float(src.frequency_hz),
                topology=src.topology,
                vin_v=float(src.vin_v),
                vout_v=float(src.vout_v),
                current_a=float(src.current_a),
                rise_ns=float(src.rise_ns),
                fall_ns=float(src.fall_ns),
                frequency_hz=f.tolist(),
                source=info,
                hot_loops=src.hot_loops,
                shared_return_resolved=shared is not None,
                victims=victims,
                ranking=scores,
                field=field_map,
                field_hz=f[idx],
                ripple_net=src.ripple_net,
                ripple_ref=src.ripple_ref,
                coil_real_a=coil.real.tolist(),
                coil_imag_a=coil.imag.tolist(),
            )
        )
    return dict(sources=output, preview=preview)
