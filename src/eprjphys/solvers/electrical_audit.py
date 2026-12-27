"""Schematic ERC, schematic<->PCB netcheck, schematic layout lint and netlist audit bundle.

Ports the connectivity checks of the reference ``easyeda-eprj3`` skill
(``scripts/lib/erc.js``, ``netcheck.js``, ``lint.js`` and ``audit.js``, MIT) onto
the core IR. Inputs are core-only: a :class:`SchematicLayoutSnapshot` (or a plain
``{refdes: {pin: net}}`` schematic netlist), an optional :class:`BoardGeometry`
(or a plain PCB pad netlist) and an optional ``design.json`` mapping.

ERC (``run_erc``)
    ``E001`` unconnected pin, ``E002`` single-pin net, ``E003`` built netlist differs
    from the design, ``E004`` duplicate designator on one sheet, ``E005`` schematic part
    without PCB footprint, ``E006`` PCB pad net disagrees with the schematic, ``E007``
    auto-named net (warning), ``E008`` two outputs drive one net (needs design pin
    directions); ``W001`` power-looking net without power flag, ``W002`` IC supply net
    without decoupling capacitor, ``W003`` net bridging two pins of one part.

Netcheck (``run_netcheck``)
    ``PAD_NET``, ``NET_MISMATCH``, ``NO_PAD``, ``EXTRA_PAD``, ``NO_FOOTPRINT``,
    ``NO_SYMBOL``, ``PAD_NO_NET``, ``PIN_FLOATING`` (all errors).

Layout lint (``run_layout_lint``)
    ``L001``-``L010`` with the reference weights; per-sheet score
    ``max(0, 100 - sum(weights))`` and the project score is the rounded mean.

Audit bundle (``build_netlist_audit_bundle``)
    ``schema: "eprj3-netlist-audit/1"`` with ``spec``, ``built``, ``mechanical``,
    ``rubric`` and ``verdictSchema`` for a context-free reviewer. It carries
    connectivity only, never coordinates, UUIDs or file paths.

Schematic coordinates stay in native 10-mil sheet units.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from eprjphys.core.gate_findings import GateFinding, GateReport, not_runnable_report
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.net_parity import PinNetIndex, pcb_terminals
from eprjphys.core.schematic_ir import BBox, SchematicLayoutSnapshot

GATE_NAME = "electrical"
AUDIT_BUNDLE_SCHEMA = "eprj3-netlist-audit/1"
SCOPE = (
    "Schematic ERC, schematic-to-PCB pin parity, schematic readability lint and a "
    "context-free netlist audit bundle. Connectivity and drawing hygiene only: return "
    "paths, plane splits, impedance, SI/PI, current capacity, IR drop and thermal "
    "behaviour need the physics solvers."
)

# Net-name families (same spellings as the reference ERC).
POWER_ISH_RE = re.compile(
    r"^(?:VCC|VDD|VSS|GND|AGND|PGND|VBAT|VBUS|VIN|VOUT|\+?\d+V\d*|3V3|5V|12V|1V8|2V5)$", re.I
)
SUPPLY_NET_RE = re.compile(
    r"^(?:VCC|VDD|VDDA|VBAT|VBUS|VIN|VOUT|AVDD|3V3|5V|1V8|2V5|\+5V|\+3V3)$", re.I
)
NC_NET_RE = re.compile(r"^(?:D?NC\d*|N/C)$", re.I)
# ``N$n`` is the reference auto name; the JLC adapter emits ``NET_AUTO_*`` and the
# client uses ``$``-prefixed internal names.
AUTO_NET_RE = re.compile(r"^(?:N\$|NET_AUTO_|\$)")
_IC_REF_RE = re.compile(r"^(?:U|IC)\d")
_CAP_REF_RE = re.compile(r"^C\d")
_CONNECTOR_REF_RE = re.compile(r"^J", re.I)
_UNIT_SUFFIX_RE = re.compile(r"[A-Z]+$")

ERC_RULES: dict[str, str] = {
    "E001": "unconnected pin",
    "E002": "single-pin net",
    "E003": "built netlist differs from the design",
    "E004": "duplicate designator on one sheet",
    "E005": "schematic part has no PCB footprint",
    "E006": "PCB pad net disagrees with the schematic",
    "E007": "auto-named net",
    "E008": "two outputs drive one net",
    "W001": "power net without power flag",
    "W002": "IC supply net without decoupling capacitor",
    "W003": "net only bridges two pins of one part",
}

NETCHECK_CODES: tuple[str, ...] = (
    "PAD_NET",
    "NET_MISMATCH",
    "NO_PAD",
    "EXTRA_PAD",
    "NO_FOOTPRINT",
    "NO_SYMBOL",
    "PAD_NO_NET",
    "PIN_FLOATING",
)

# code -> (severity, weight, text); weights drive the 0-100 layout score.
LINT_RULES: dict[str, tuple[str, int, str]] = {
    "L001": ("error", 10, "symbols overlap"),
    "L002": ("error", 6, "part outside every block frame"),
    "L003": ("error", 6, "non-orthogonal wire"),
    "L004": ("error", 10, "wire crosses a symbol body"),
    "L005": ("warning", 3, "block frames overlap"),
    "L006": ("warning", 3, "text sits on top of a part"),
    "L007": ("warning", 3, "part outside the drawing frame"),
    "L008": ("warning", 1, "coordinate off the 10 mil grid"),
    "L009": ("warning", 2, "net label sits on a part"),
    "L010": ("warning", 2, "wire endpoint dangles (touches nothing)"),
}

FRAME_A4_SHEET: BBox = (0.0, 0.0, 1170.0, 825.0)
SHEET_GRID = 10.0
BLOCK_MIN_SIZE = 80.0
_EPS = 1e-6
_TOUCH_EPS = 0.01
_PAD_NO_NET_PREVIEW = 6


# ---------------------------------------------------------------------------
# Result containers
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ElectricalCheck:
    """Findings of one sub-check (``erc``, ``netcheck`` or ``lint``)."""

    name: str
    findings: list[GateFinding] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    score: int | None = None

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def passed(self) -> bool:
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "passed": self.passed,
            "errors": self.error_count,
            "warnings": self.warning_count,
            "stats": self.stats,
            "findings": [f.to_dict() for f in sorted(self.findings, key=GateFinding.sort_key)],
        }
        if self.score is not None:
            out["score"] = self.score
        return out


class ElectricalGateReport(dict[str, Any]):
    """The ``GateReport.build()`` dict plus read-only helpers for older call sites."""

    @property
    def error_count(self) -> int:
        return int((self.get("summary") or {}).get("errors", 0) or 0)

    @property
    def warning_count(self) -> int:
        return int((self.get("summary") or {}).get("warnings", 0) or 0)

    @property
    def passed(self) -> bool:
        return bool(self.get("ok"))

    @property
    def audit_bundle(self) -> dict[str, Any] | None:
        bundle = self.get("bundle")
        return bundle if isinstance(bundle, dict) else None

    def to_dict(self) -> dict[str, Any]:
        out = dict(self)
        if "bundle" in out:
            out["audit_bundle"] = out["bundle"]
        return out


# ---------------------------------------------------------------------------
# Normalised inputs
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _PinRef:
    ref: str
    num: str
    name: str = ""


@dataclass(slots=True)
class _Net:
    name: str
    pins: list[_PinRef] = field(default_factory=list)
    flags: int = 0


@dataclass(slots=True)
class _Unconnected:
    ref: str
    num: str
    name: str
    x: float | None
    y: float | None


@dataclass(slots=True)
class _Sheet:
    label: str
    nets: dict[str, _Net] = field(default_factory=dict)
    unconnected: list[_Unconnected] = field(default_factory=list)
    segments: list[tuple[float, float, float, float]] = field(default_factory=list)
    # ref -> number of symbol occurrences / pin-number multiset (for E004)
    symbol_counts: dict[str, int] = field(default_factory=dict)
    pin_numbers: dict[str, list[str]] = field(default_factory=dict)
    component_count: int = 0
    pin_count: int = 0


@dataclass(slots=True)
class _Schematic:
    name: str
    sheets: list[_Sheet]
    no_connect: set[str]
    net_aliases: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _Pcb:
    name: str
    pads: list[tuple[str, str, str]]  # (ref, pin, net or "")
    non_pin_count: int = 0
    net_aliases: dict[str, str] = field(default_factory=dict)
    superseded_pad_net_count: int = 0


@dataclass(slots=True)
class _DesignPart:
    id: str
    ref: str
    pins: dict[str, str]
    pin_dirs: dict[str, str]
    bridge_ok: bool
    value: Any
    symbol: str


@dataclass(slots=True)
class _Design:
    name: str
    parts: list[_DesignPart]
    powers: dict[str, Any]
    expect: Any
    unit_base: dict[str, str]

    def part(self, ref: str) -> _DesignPart | None:
        for part in self.parts:
            if part.id == ref or part.ref == ref:
                return part
        return None

    def net_of(self, ref: str, num: str) -> str | None:
        part = self.part(ref)
        if part is None:
            return None
        net = part.pins.get(str(num))
        return net if net and not NC_NET_RE.match(net) else None

    def no_connect_pins(self) -> set[str]:
        return {
            f"{p.ref}.{num}"
            for p in self.parts
            for num, net in p.pins.items()
            if NC_NET_RE.match(net)
        }


def _pin_map(raw: Any) -> dict[str, str]:
    pins: dict[str, str] = {}
    if isinstance(raw, Mapping):
        for num, net in raw.items():
            if net is None or net == "":
                continue
            pins[str(num)] = str(net)
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            num, _, net = str(item).partition(":")
            if num.strip() and net.strip():
                pins[num.strip()] = net.strip()
    return pins


def _pin_dirs(part: Mapping[str, Any]) -> dict[str, str]:
    dirs: dict[str, str] = {}
    raw_dirs = part.get("pinDirs")
    if isinstance(raw_dirs, Mapping):
        dirs.update({str(k): str(v).upper() for k, v in raw_dirs.items() if v})
    symbol = part.get("symbol")
    spec = symbol.get("pins") if isinstance(symbol, Mapping) else None
    if isinstance(spec, (list, tuple)):
        for item in spec:
            if isinstance(item, str):
                fields = [t.strip() for t in item.split(":")]
                if len(fields) >= 3 and fields[0] and fields[2]:
                    dirs.setdefault(fields[0], fields[2].upper())
            elif isinstance(item, Mapping) and item.get("num") and item.get("dir"):
                dirs.setdefault(str(item["num"]), str(item["dir"]).upper())
    return dirs


def _symbol_name(part: Mapping[str, Any]) -> str:
    symbol = part.get("symbol")
    if isinstance(symbol, str):
        return symbol
    if isinstance(symbol, Mapping) and symbol.get("name"):
        return str(symbol["name"])
    return str(part.get("ic")) if part.get("ic") else "inline"


def _normalize_design(design: Mapping[str, Any] | None) -> _Design | None:
    """Minimal ``design.json`` normalisation (parts/pins/units/powers/expect)."""
    if not isinstance(design, Mapping):
        return None
    parts: list[_DesignPart] = []
    unit_base: dict[str, str] = {}
    raw_parts = design.get("parts")
    for raw in raw_parts if isinstance(raw_parts, list) else []:
        if not isinstance(raw, Mapping):
            continue
        pid = str(raw.get("id") or "").strip()
        if not pid:
            continue
        bridge_ok = str(raw.get("bridge") or "").lower() == "ok"
        units = raw.get("units")
        if isinstance(units, list) and units:
            for unit in units:
                if not isinstance(unit, Mapping):
                    continue
                uid = f"{pid}{unit.get('id', '')}"
                unit_base[uid] = pid
                parts.append(
                    _DesignPart(
                        id=uid,
                        ref=pid,
                        pins=_pin_map(unit.get("pins")),
                        pin_dirs=_pin_dirs(unit) or _pin_dirs(raw),
                        bridge_ok=bridge_ok,
                        value=raw.get("value"),
                        symbol=_symbol_name(raw),
                    )
                )
            continue
        base = str(raw.get("multiUnitBase") or pid)
        if base != pid:
            unit_base[pid] = base
        parts.append(
            _DesignPart(
                id=pid,
                ref=base,
                pins=_pin_map(raw.get("pins")),
                pin_dirs=_pin_dirs(raw),
                bridge_ok=bridge_ok,
                value=raw.get("value"),
                symbol=_symbol_name(raw),
            )
        )
    powers: dict[str, Any] = {}
    raw_powers = design.get("powers")
    if isinstance(raw_powers, Mapping):
        powers.update({str(k): v for k, v in raw_powers.items()})
    elif isinstance(raw_powers, (list, tuple)):
        powers.update({str(name): True for name in raw_powers if name})
    nets = design.get("nets")
    if isinstance(nets, Mapping):
        for name, spec in nets.items():
            if isinstance(spec, Mapping) and spec.get("power"):
                powers[str(name)] = spec["power"]
    expect = design.get("expect")
    return _Design(
        name=str(design.get("name") or ""),
        parts=parts,
        powers=powers,
        expect=expect if isinstance(expect, Mapping) else None,
        unit_base=unit_base,
    )


def _page_order(snapshot: SchematicLayoutSnapshot) -> list[str]:
    pages = list(dict.fromkeys(snapshot.pages))
    seen = set(pages)
    extra: set[str] = set()
    for group in (
        snapshot.pins,
        snapshot.symbols,
        snapshot.wires,
        snapshot.labels,
        snapshot.texts,
        snapshot.frames,
    ):
        for item in group:
            page = item.page_name
            if page not in seen:
                extra.add(page)
    pages.extend(sorted(extra))
    return pages


def _sheet_from_snapshot(snapshot: SchematicLayoutSnapshot, page: str) -> _Sheet:
    sheet = _Sheet(label=page or "sheet")
    pins = [p for p in snapshot.pins if p.page_name == page and p.refdes and p.refdes != "?"]
    pins.sort(key=lambda p: (p.refdes, p.pin_number))
    for pin in pins:
        sheet.pin_numbers.setdefault(pin.refdes, []).append(pin.pin_number)
        if pin.no_connect and NC_NET_RE.fullmatch(pin.net):
            continue
        if pin.net:
            net = sheet.nets.setdefault(pin.net, _Net(pin.net))
            net.pins.append(_PinRef(pin.refdes, pin.pin_number, pin.pin_name))
        elif not pin.no_connect:
            sheet.unconnected.append(
                _Unconnected(pin.refdes, pin.pin_number, pin.pin_name, pin.x_sheet, pin.y_sheet)
            )
    sheet.pin_count = len(pins)
    # power flags / net ports: count per net, preferring label records
    label_flags: dict[str, int] = {}
    for lbl in snapshot.labels:
        if lbl.page_name == page and lbl.kind in ("power", "port") and (lbl.net or lbl.text):
            key = lbl.net or lbl.text
            label_flags[key] = label_flags.get(key, 0) + 1
    symbol_flags: dict[str, int] = {}
    refs: set[str] = set()
    for sym in snapshot.symbols:
        if sym.page_name != page:
            continue
        if sym.is_power_flag or sym.is_net_port:
            key = sym.value or sym.refdes
            if key:
                symbol_flags[key] = symbol_flags.get(key, 0) + 1
            continue
        if sym.refdes and sym.refdes != "?":
            sheet.symbol_counts[sym.refdes] = sheet.symbol_counts.get(sym.refdes, 0) + 1
            refs.add(sym.refdes)
    for name, net in sheet.nets.items():
        net.flags = max(label_flags.get(name, 0), symbol_flags.get(name, 0))
    sheet.component_count = len(refs | set(sheet.pin_numbers))
    sheet.segments = [
        (w.start[0], w.start[1], w.end[0], w.end[1]) for w in snapshot.wires if w.page_name == page
    ]
    sheet.nets = {k: sheet.nets[k] for k in sorted(sheet.nets)}
    return sheet


def _schematic_view(
    snapshot: SchematicLayoutSnapshot | None,
    netlist: Mapping[str, Mapping[str, Any]] | None,
) -> _Schematic | None:
    if isinstance(snapshot, SchematicLayoutSnapshot) and (snapshot.pins or snapshot.symbols):
        sheets = [_sheet_from_snapshot(snapshot, page) for page in _page_order(snapshot)]
        sheets = [s for s in sheets if s.pin_count or s.component_count or s.segments]
        no_connect = {f"{p.refdes}.{p.pin_number}" for p in snapshot.pins if p.no_connect}
        return _Schematic(
            name=snapshot.name,
            sheets=sheets or [_Sheet("sheet")],
            no_connect=no_connect,
            net_aliases=snapshot.net_aliases,
        )
    if isinstance(netlist, Mapping) and netlist:
        sheet = _Sheet(label="netlist")
        for ref in sorted(netlist, key=str):
            pins = netlist[ref]
            if not isinstance(pins, Mapping):
                continue
            for num in sorted(pins, key=str):
                net = str(pins[num] or "")
                sheet.pin_numbers.setdefault(str(ref), []).append(str(num))
                if net:
                    sheet.nets.setdefault(net, _Net(net)).pins.append(_PinRef(str(ref), str(num)))
                else:
                    sheet.unconnected.append(_Unconnected(str(ref), str(num), "", None, None))
        sheet.pin_count = sum(len(v) for v in sheet.pin_numbers.values())
        sheet.component_count = len(sheet.pin_numbers)
        sheet.nets = {k: sheet.nets[k] for k in sorted(sheet.nets)}
        return _Schematic(name="", sheets=[sheet], no_connect=set())
    return None


def _pcb_view(
    board: BoardGeometry | None,
    pcb_netlist: Mapping[str, Mapping[str, Any]] | None,
) -> _Pcb | None:
    if isinstance(board, BoardGeometry) and board.pads:
        return _Pcb(
            name=board.name or "pcb",
            pads=pcb_terminals(board),
            non_pin_count=sum(not p.is_netlist_pin for p in board.pads),
            net_aliases=board.net_aliases,
            superseded_pad_net_count=board.superseded_pad_net_count,
        )
    if isinstance(pcb_netlist, Mapping) and pcb_netlist:
        rows: list[tuple[str, str, str]] = []
        for ref in sorted(pcb_netlist, key=str):
            pins = pcb_netlist[ref]
            if not isinstance(pins, Mapping):
                continue
            for num in sorted(pins, key=str):
                net = str(pins[num] or "")
                rows.append((str(ref), str(num), "" if is_unassigned_net_name(net) else net))
        return _Pcb(name="pcb", pads=rows)
    return None


def _ref_normalizer(pcb: _Pcb | None, unit_base: Mapping[str, str]):
    """Fold multi-unit designators (``U34A``) onto the PCB base designator (``U34``)."""
    pcb_refs = {ref for ref, _num, _net in pcb.pads} if pcb else set()

    def norm(ref: str) -> str:
        if ref in unit_base:
            return unit_base[ref]
        if ref in pcb_refs:
            return ref
        base = _UNIT_SUFFIX_RE.sub("", ref)
        return base if base and base != ref and base in pcb_refs else ref

    return norm


@dataclass(slots=True)
class _PinParity:
    schematic: dict[str, str]
    pcb: dict[str, str]
    renames: dict[str, str]
    conflicts: set[str]
    stats: dict[str, int]

    def matches(self, pin: str) -> bool:
        net = self.schematic[pin]
        return pin not in self.conflicts and self.pcb[pin] == self.renames.get(net, net)


def _pin_parity(sch: _Schematic, pcb: _Pcb, norm: Callable[[str], str]) -> _PinParity:
    """Compare complete normalized terminal groups before matching individual pins."""
    connected = (
        (norm(p.ref), p.num, name)
        for sheet in sch.sheets
        for name, net in sheet.nets.items()
        for p in net.pins
        if p.ref != "?"
    )
    # An explicit NC on one unit/page cannot silently disappear behind a
    # named assignment of that very terminal on another unit/page.
    no_connect = (
        (norm(ref), pin, "")
        for key in sch.no_connect
        for ref, pin in [key.split(".", 1)]
    )
    schematic = PinNetIndex(chain(connected, no_connect))
    layout = PinNetIndex((norm(r), p, n) for r, p, n in pcb.pads)
    renames = schematic.proven_renames(layout, sch.net_aliases, pcb.net_aliases)
    auto = {
        s for s, b in renames.items()
        if sch.net_aliases.get(b) != s and pcb.net_aliases.get(s) != b
    }

    def by_pin(index: PinNetIndex) -> dict[str, str]:
        rows = {f"{r}.{p}": n for (r, p), n in index.names.items() if n}
        for (r, p), names in index.conflicts.items():
            rows[f"{r}.{p}"] = " / ".join(sorted(n or "(no net)" for n in names))
        return rows

    stats = {
        "auto_rename_net_count": len(auto),
        "auto_rename_pin_count": sum(len(schematic.groups[n]) for n in auto),
        "explicit_alias_count": len(sch.net_aliases),
        "pcb_alias_count": len(pcb.net_aliases),
        "superseded_pad_net_count": pcb.superseded_pad_net_count,
        "non_pin_count": pcb.non_pin_count,
    }
    conflicts = {f"{r}.{p}" for r, p in schematic.conflicts.keys() | layout.conflicts.keys()}
    return _PinParity(by_pin(schematic), by_pin(layout), renames, conflicts, stats)


def _coerce_inputs(
    schematic: SchematicLayoutSnapshot | Mapping[str, Any] | _Schematic | None,
    pcb_board: BoardGeometry | None,
    pcb_netlist: Mapping[str, Any] | None,
    design: Mapping[str, Any] | _Design | None,
) -> tuple[_Schematic | None, _Pcb | None, _Design | None]:
    if isinstance(schematic, _Schematic):
        sch: _Schematic | None = schematic
    elif isinstance(schematic, SchematicLayoutSnapshot):
        sch = _schematic_view(schematic, None)
    else:
        sch = _schematic_view(None, schematic)
    pcb = _pcb_view(pcb_board, pcb_netlist)
    d = design if isinstance(design, _Design) else _normalize_design(design)
    return sch, pcb, d


# ---------------------------------------------------------------------------
# Geometry helpers (sheet units)
# ---------------------------------------------------------------------------


def _norm_rect(b: BBox) -> BBox:
    x0, y0, x1, y1 = b
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _expand(r: BBox, pad: float) -> BBox:
    return (r[0] - pad, r[1] - pad, r[2] + pad, r[3] + pad)


def _rects_overlap(a: BBox, b: BBox) -> bool:
    return a[0] < b[2] - _EPS and b[0] < a[2] - _EPS and a[1] < b[3] - _EPS and b[1] < a[3] - _EPS


def _rect_contains(r: BBox, x: float, y: float) -> bool:
    return r[0] - _EPS <= x <= r[2] + _EPS and r[1] - _EPS <= y <= r[3] + _EPS


def _rect_contains_rect(outer: BBox, inner: BBox) -> bool:
    return (
        inner[0] >= outer[0] - _EPS
        and inner[2] <= outer[2] + _EPS
        and inner[1] >= outer[1] - _EPS
        and inner[3] <= outer[3] + _EPS
    )


def _point_seg_dist(x: float, y: float, s: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = s
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < _EPS:
        return math.hypot(x - x1, y - y1)
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / l2))
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))


def _round3(v: float) -> float:
    return math.floor(float(v) * 1000.0 + 0.5) / 1000.0


def _key(x: float, y: float) -> tuple[float, float]:
    return (_round3(x), _round3(y))


def _fmt(v: float) -> str:
    return f"{_round3(v):g}"


def _off_grid(v: float) -> bool:
    return abs(v - round(v / SHEET_GRID) * SHEET_GRID) > 1e-6


# ---------------------------------------------------------------------------
# ERC
# ---------------------------------------------------------------------------


def _erc_findings(
    sch: _Schematic, pcb: _Pcb | None, design: _Design | None, *, check_pcb: bool
) -> tuple[list[GateFinding], dict[str, Any]]:
    out: list[GateFinding] = []
    unit_base = design.unit_base if design else {}
    norm = _ref_normalizer(pcb, unit_base)
    unused = (design.no_connect_pins() if design else set()) | sch.no_connect

    net_sheet_count: dict[str, int] = {}
    for sheet in sch.sheets:
        for name in sheet.nets:
            net_sheet_count[name] = net_sheet_count.get(name, 0) + 1

    sheet_stats: list[dict[str, Any]] = []
    for sheet in sch.sheets:
        page = sheet.label

        # E001 unconnected pins
        for u in sheet.unconnected:
            if f"{norm(u.ref)}.{u.num}" in unused:
                continue
            d_net = design.net_of(norm(u.ref), u.num) if design else None
            metrics: dict[str, Any] = {"pin": u.num, "page": page}
            where = ""
            if u.x is not None and u.y is not None:
                metrics.update(x_sheet=u.x, y_sheet=u.y)
                where = f" at {_fmt(u.x)},{_fmt(u.y)}"
                best: tuple[float, float, float] | None = None
                for s in sheet.segments:
                    for px, py in ((s[0], s[1]), (s[2], s[3])):
                        d = math.hypot(px - u.x, py - u.y)
                        if best is None or d < best[0]:
                            best = (d, px, py)
                if best is not None:
                    metrics.update(nearest_wire_end_sheet=[best[1], best[2]], gap_sheet=best[0])
            label = f" ({u.name})" if u.name else ""
            out.append(
                GateFinding(
                    "E001",
                    "error",
                    f"Unconnected pin {u.ref}.{u.num}{label}{where} on sheet '{page}'"
                    + (f"; design net '{d_net}'." if d_net else "."),
                    fix=(
                        f"End a wire of net '{d_net}' at this pin tip."
                        if d_net
                        else f"Connect {u.ref}.{u.num} to a net or mark it no-connect (NC)."
                    ),
                    refdes=(u.ref,),
                    nets=(d_net,) if d_net else (),
                    metrics=metrics,
                )
            )

        # E004 duplicate designators. Units of one multi-part symbol share the base
        # designator but carry disjoint pin numbers, so only flag a repeated
        # designator whose pin numbers repeat too (or that has no pins at all).
        for ref, count in sorted(sheet.symbol_counts.items()):
            if count < 2:
                continue
            nums = sheet.pin_numbers.get(ref, [])
            if nums and len(set(nums)) == len(nums):
                continue
            out.append(
                GateFinding(
                    "E004",
                    "error",
                    f"Duplicate designator '{ref}' ({count}x) on sheet '{page}'.",
                    fix=f"Give each occurrence of '{ref}' a unique designator.",
                    refdes=(ref,),
                    metrics={"page": page, "count": count},
                )
            )

        pin_count_by_ref = {ref: len(nums) for ref, nums in sheet.pin_numbers.items()}
        for name, net in sheet.nets.items():
            pins = net.pins
            # E002 single-pin net (cross-sheet nets and NC conventions are exempt)
            if (
                len(pins) == 1
                and not net.flags
                and net_sheet_count.get(name, 0) < 2
                and not NC_NET_RE.match(name)
            ):
                p = pins[0]
                out.append(
                    GateFinding(
                        "E002",
                        "error",
                        f"Net '{name}' has only one pin ({p.ref}.{p.num}) on sheet '{page}'.",
                        fix=(
                            f"Wire every other pin of '{name}' to it, or mark the pin no-connect "
                            "if it is intentionally unused."
                        ),
                        refdes=(p.ref,),
                        nets=(name,),
                        metrics={"page": page, "pin": p.num},
                    )
                )
            # E007 auto-named net
            if AUTO_NET_RE.match(name):
                out.append(
                    GateFinding(
                        "E007",
                        "warning",
                        f"Auto-named net '{name}' on sheet '{page}': pins touch but no "
                        "label names the net.",
                        fix="Give the net a meaningful name with a net label (e.g. SPI_CLK).",
                        nets=(name,),
                        metrics={"page": page},
                    )
                )
            # W003 two pins of the same part
            refs = {p.ref for p in pins}
            if len(pins) == 2 and len(refs) == 1:
                ref = pins[0].ref
                part = design.part(ref) if design else None
                bridged = part is None or part.bridge_ok or bool(_CONNECTOR_REF_RE.match(ref))
                connectorish = pin_count_by_ref.get(ref, 0) >= 6
                power_net = bool(design and name in design.powers)
                if not bridged and not connectorish and not power_net:
                    out.append(
                        GateFinding(
                            "W003",
                            "warning",
                            f"Net '{name}' only bridges two pins of {ref} on sheet '{page}'.",
                            fix=(
                                f"Check the pin map of {ref}; one of the two pins is usually a "
                                "typo. Declare bridge: ok on the part if the bridge is intended."
                            ),
                            refdes=(ref,),
                            nets=(name,),
                            metrics={"page": page, "pins": sorted(p.num for p in pins)},
                        )
                    )
            # W001 power-looking net without power flag
            if POWER_ISH_RE.match(name) and not net.flags:
                out.append(
                    GateFinding(
                        "W001",
                        "warning",
                        f"Power net '{name}' has no power flag on sheet '{page}' "
                        "(drawn as a plain wire).",
                        fix=f"Place a power flag for '{name}' (or declare it in design powers).",
                        nets=(name,),
                        metrics={"page": page},
                    )
                )

        # W002 IC supply net without a decoupling capacitor
        for name, net in sheet.nets.items():
            if not SUPPLY_NET_RE.match(name):
                continue
            users = sorted({p.ref for p in net.pins if p.ref != "?"})
            ics = [r for r in users if _IC_REF_RE.match(r)]
            if ics and not any(_CAP_REF_RE.match(r) for r in users):
                out.append(
                    GateFinding(
                        "W002",
                        "warning",
                        f"Supply net '{name}' powers {', '.join(ics)} with no decoupling "
                        f"capacitor on sheet '{page}'.",
                        fix=f"Add a 100 nF capacitor from '{name}' to ground next to each IC.",
                        refdes=tuple(ics),
                        nets=(name,),
                        metrics={"page": page},
                    )
                )

        sheet_stats.append(
            {
                "sheet": page,
                "components": sheet.component_count,
                "pins": sheet.pin_count,
                "nets": len(sheet.nets),
                "unconnected": len(sheet.unconnected),
            }
        )

    built: dict[str, set[str]] = {}
    for sheet in sch.sheets:
        for name, net in sheet.nets.items():
            built.setdefault(name, set()).update(f"{p.ref}.{p.num}" for p in net.pins)

    # E003 design intent vs built netlist (merged across sheets)
    if design is not None:
        expected: dict[str, set[str]] = {}
        for part in design.parts:
            for num, name in part.pins.items():
                expected.setdefault(name, set()).add(f"{part.ref}.{num}")
        for name in sorted(expected):
            if NC_NET_RE.match(name):
                continue
            want = expected[name]
            have = built.get(name)
            if have is None:
                out.append(
                    GateFinding(
                        "E003",
                        "error",
                        f"Design net '{name}' is missing from the built schematic.",
                        fix=f"Draw the wires/labels that carry '{name}' between its pins.",
                        nets=(name,),
                        metrics={"expected": sorted(want)},
                    )
                )
                continue
            missing = sorted(want - have)
            extra = sorted(have - want)
            if missing or extra:
                msg = f"Net '{name}' differs from the design"
                if missing:
                    msg += f"; missing {', '.join(missing)}"
                if extra:
                    msg += f"; extra {', '.join(extra)}"
                out.append(
                    GateFinding(
                        "E003",
                        "error",
                        msg + ".",
                        fix=(
                            f"Make net '{name}' reach {', '.join(missing)}."
                            if missing
                            else f"Move {', '.join(extra)} off net '{name}' as the design asks."
                        ),
                        nets=(name,),
                        metrics={"missing": missing, "extra": extra},
                    )
                )
        for name in sorted(built):
            if NC_NET_RE.match(name) or name in expected:
                continue
            out.append(
                GateFinding(
                    "E003",
                    "error",
                    f"Built net '{name}' is not in the design.",
                    fix=f"Rename the net '{name}' to a design net, or add it to the design.",
                    nets=(name,),
                    metrics={"built": sorted(built[name])},
                )
            )

        # E008 two outputs on one net (directions come from the design only)
        dirs = {p.ref: p.pin_dirs for p in design.parts if p.pin_dirs}
        dirs.update({p.id: p.pin_dirs for p in design.parts if p.pin_dirs})
        for sheet in sch.sheets:
            for name, net in sheet.nets.items():
                outs = [p for p in net.pins if dirs.get(p.ref, {}).get(str(p.num)) == "O"]
                if len(outs) >= 2:
                    pins = [f"{p.ref}.{p.num}" for p in outs]
                    out.append(
                        GateFinding(
                            "E008",
                            "error",
                            f"Net '{name}' is driven by {len(outs)} outputs ({', '.join(pins)}) "
                            f"on sheet '{sheet.label}'.",
                            fix=(
                                "Keep one driver per net: make the other side an input/high-Z "
                                "or isolate it through a gate or resistor."
                            ),
                            refdes=tuple(sorted({p.ref for p in outs})),
                            nets=(name,),
                            metrics={"page": sheet.label, "pins": pins},
                        )
                    )

    # E005 / E006 PCB agreement
    if check_pcb and pcb is not None:
        parity = _pin_parity(sch, pcb, norm)
        sch_by_pin, pcb_by_pin = parity.schematic, parity.pcb
        pcb_refs = {norm(r) for r, _n, _net in pcb.pads}
        for pin in sorted(sch_by_pin):
            net = sch_by_pin[pin]
            ref = pin.split(".", 1)[0]
            pcb_net = pcb_by_pin.get(pin)
            if pcb_net is None:
                if ref in pcb_refs:
                    out.append(
                        GateFinding(
                            "E006",
                            "error",
                            f"PCB pad {pin} has no net, but the schematic puts it on '{net}'.",
                            fix="Re-import the schematic changes into the PCB.",
                            refdes=(ref,),
                            nets=(net,),
                            metrics={"pin": pin},
                        )
                    )
                continue
            if not parity.matches(pin):
                out.append(
                    GateFinding(
                        "E006",
                        "error",
                        f"PCB pad {pin} is on net '{pcb_net}' but the schematic puts it "
                        f"on '{net}'.",
                        fix=(
                            "Re-import the schematic changes; if it persists fix the pin map "
                            f"of {ref}."
                        ),
                        refdes=(ref,),
                        nets=tuple(sorted({net, pcb_net})),
                        metrics={"pin": pin, "pcb_net": pcb_net, "schematic_net": net},
                    )
                )
        for ref in sorted({k.split(".", 1)[0] for k in sch_by_pin}):
            if ref not in pcb_refs and ref != "?":
                out.append(
                    GateFinding(
                        "E005",
                        "error",
                        f"Part '{ref}' is in the schematic but has no PCB footprint.",
                        fix=f"Assign a footprint to '{ref}' and update the PCB.",
                        refdes=(ref,),
                    )
                )

    stats = {
        "sheets": sheet_stats,
        "nets": len(built),
        "design": design is not None,
        "pcb_compared": bool(check_pcb and pcb is not None),
    }
    return out, stats


def run_erc(
    schematic: SchematicLayoutSnapshot | Mapping[str, Mapping[str, Any]],
    *,
    design: Mapping[str, Any] | None = None,
    pcb_board: BoardGeometry | None = None,
    pcb_netlist: Mapping[str, Mapping[str, Any]] | None = None,
    check_pcb: bool = True,
) -> ElectricalCheck:
    """Schematic ERC (``E001``-``E008``, ``W001``-``W003``).

    ``schematic`` is a layout snapshot or a plain ``{refdes: {pin: net}}`` netlist
    (empty net = unconnected). ``E003``/``E008`` need ``design``; ``E005``/``E006``
    need a PCB side (``pcb_board`` or ``pcb_netlist``) and ``check_pcb``.
    """
    sch, pcb, d = _coerce_inputs(schematic, pcb_board, pcb_netlist, design)
    if sch is None:
        return ElectricalCheck("erc", stats={"runnable": False})
    findings, stats = _erc_findings(sch, pcb, d, check_pcb=check_pcb)
    return ElectricalCheck("erc", findings=findings, stats=stats)


# ---------------------------------------------------------------------------
# Netcheck
# ---------------------------------------------------------------------------


def _netcheck(
    sch: _Schematic, pcb: _Pcb, design: _Design | None
) -> tuple[list[GateFinding], list[dict[str, Any]], dict[str, Any]]:
    norm = _ref_normalizer(pcb, design.unit_base if design else {})
    no_connect = (design.no_connect_pins() if design else set()) | {
        f"{norm(k.split('.', 1)[0])}.{k.split('.', 1)[1]}" for k in sch.no_connect
    }
    parity = _pin_parity(sch, pcb, norm)
    sch_by_pin, pcb_by_pin = parity.schematic, parity.pcb
    sch_nets = {name for sheet in sch.sheets for name in sheet.nets}
    sch_refs = {k.split(".", 1)[0] for k in (*sch_by_pin, *no_connect)}
    unconnected: list[tuple[str, str, str]] = []
    for sheet in sch.sheets:
        for u in sheet.unconnected:
            if f"{norm(u.ref)}.{u.num}" not in no_connect:
                unconnected.append((u.ref, u.num, sheet.label))

    issues: list[dict[str, Any]] = []
    netless: list[str] = []
    for ref, num, net in pcb.pads:
        key = f"{norm(ref)}.{num}"
        if not net and key not in no_connect:
            netless.append(key)
    raw_pcb_refs = {ref for ref, _n, _net in pcb.pads}

    for key in sorted(sch_by_pin):
        net = sch_by_pin[key]
        ref = key.split(".", 1)[0]
        if key not in pcb_by_pin:
            if ref in raw_pcb_refs:
                issues.append(
                    {
                        "code": "PAD_NET",
                        "pin": key,
                        "net": net,
                        "msg": f"Schematic puts {key} on '{net}' but its PCB pad has no net.",
                        "fix": "Re-import the schematic changes into the PCB.",
                    }
                )
            else:
                issues.append(
                    {
                        "code": "NO_PAD",
                        "pin": key,
                        "net": net,
                        "msg": (
                            f"{key} is on schematic net '{net}' but the footprint has no pad "
                            "for it."
                        ),
                        "fix": (
                            "Use a footprint whose pads cover every mapped pin, or drop the pin."
                        ),
                    }
                )
            continue
        pcb_net = pcb_by_pin[key]
        if not parity.matches(key):
            message = (
                f"{key} has conflicting assignments (schematic '{net}', PCB '{pcb_net}')."
                if key in parity.conflicts
                else f"{key}: schematic net '{net}' differs from PCB net '{pcb_net}'."
            )
            issues.append(
                {
                    "code": "NET_MISMATCH",
                    "pin": key,
                    "net": net,
                    "pcbNet": pcb_net,
                    "msg": message,
                    "fix": (
                        f"Re-import the schematic changes; if it persists fix the pin map of {ref}."
                    ),
                }
            )
    for key in sorted(pcb_by_pin):
        if key not in sch_by_pin:
            ref, num = key.split(".", 1)
            issues.append(
                {
                    "code": "EXTRA_PAD",
                    "pin": key,
                    "net": pcb_by_pin[key],
                    "msg": (
                        f"PCB pad {key} is on net '{pcb_by_pin[key]}' but the schematic has "
                        "no such pin."
                    ),
                    "fix": (
                        f"Add pin {num} to {ref} in the schematic, or use a symbol matching "
                        "the footprint."
                    ),
                }
            )
    pcb_refs = {norm(r) for r in raw_pcb_refs}
    for ref in sorted(sch_refs - pcb_refs):
        if ref == "?":
            continue
        issues.append(
            {
                "code": "NO_FOOTPRINT",
                "ref": ref,
                "msg": f"Part {ref} is in the schematic but has no footprint on the PCB.",
                "fix": f"Assign a footprint to {ref} and update the PCB.",
            }
        )
    for ref in sorted(pcb_refs - sch_refs):
        issues.append(
            {
                "code": "NO_SYMBOL",
                "ref": ref,
                "msg": f"Footprint {ref} is on the PCB but has no schematic symbol.",
                "fix": f"Add a schematic symbol for {ref} or delete the stray footprint.",
            }
        )
    if netless:
        preview = " ".join(netless[:_PAD_NO_NET_PREVIEW]) + (
            " ..." if len(netless) > _PAD_NO_NET_PREVIEW else ""
        )
        issues.append(
            {
                "code": "PAD_NO_NET",
                "count": len(netless),
                "pins": sorted(netless),
                "msg": f"{len(netless)} PCB pad(s) without a net: {preview}",
                "fix": "Map every footprint pad in the schematic, then update the PCB.",
            }
        )
    for ref, num, where in sorted(unconnected):
        issues.append(
            {
                "code": "PIN_FLOATING",
                "pin": f"{ref}.{num}",
                "where": where,
                "msg": f"Schematic pin {ref}.{num} connects to nothing (sheet '{where}').",
                "fix": "End a wire at this pin tip, or mark the pin no-connect (NC).",
            }
        )

    findings: list[GateFinding] = []
    for issue in issues:
        pin = issue.get("pin")
        ref = issue.get("ref") or (str(pin).split(".", 1)[0] if pin else None)
        nets = tuple(sorted({n for n in (issue.get("net"), issue.get("pcbNet")) if n}))
        metrics = {k: v for k, v in issue.items() if k not in ("code", "msg", "fix", "ref", "net")}
        findings.append(
            GateFinding(
                issue["code"],
                "error",
                issue["msg"],
                fix=issue["fix"],
                refdes=(ref,) if ref else (),
                nets=nets,
                metrics=metrics,
            )
        )
    summary = {
        **parity.stats,
        "schematic": {"pins": len(sch_by_pin), "nets": len(sch_nets), "parts": len(sch_refs)},
        "pcb": [{"pcb": pcb.name, "pads": len(pcb.pads)}],
        "unconnected": len(unconnected),
    }
    return findings, issues, summary


def run_netcheck(
    schematic: SchematicLayoutSnapshot | Mapping[str, Mapping[str, Any]],
    pcb_board: BoardGeometry | None = None,
    *,
    pcb_netlist: Mapping[str, Mapping[str, Any]] | None = None,
    design: Mapping[str, Any] | None = None,
) -> ElectricalCheck:
    """Pin-by-pin schematic vs PCB comparison (``PAD_NET`` ... ``PIN_FLOATING``)."""
    sch, pcb, d = _coerce_inputs(schematic, pcb_board, pcb_netlist, design)
    if sch is None or pcb is None:
        return ElectricalCheck("netcheck", stats={"runnable": False})
    findings, _issues, summary = _netcheck(sch, pcb, d)
    return ElectricalCheck("netcheck", findings=findings, stats={"match": not findings, **summary})


# ---------------------------------------------------------------------------
# Layout lint
# ---------------------------------------------------------------------------


def _lint_page(snapshot: SchematicLayoutSnapshot, page: str) -> tuple[list[GateFinding], int, dict]:
    from eprjphys.core.ota_registry import get_ota_domain

    ota_weights = get_ota_domain("protection_and_audit").get("lint_weights") or {}
    findings: list[GateFinding] = []
    weights = 0

    def add(code: str, message: str, **kwargs: Any) -> None:
        nonlocal weights
        severity, default_weight, text = LINT_RULES[code]
        weight = int(round(ota_weights[code])) if code in ota_weights else default_weight
        weights += weight
        metrics = {"page": page or "sheet", "rule": text, **kwargs.pop("metrics", {})}
        findings.append(GateFinding(code, severity, message, metrics=metrics, **kwargs))

    label = page or "sheet"
    symbols = [s for s in snapshot.symbols if s.page_name == page]
    real = [
        s
        for s in symbols
        if not s.is_power_flag and not s.is_net_port and s.refdes and s.refdes != "?"
    ]
    real.sort(key=lambda s: (s.refdes, s.origin_x, s.origin_y))
    extents = [_norm_rect(s.bbox_sheet) for s in real]
    page_frames = [f for f in snapshot.frames if f.page_name == page]
    blocks = sorted(
        _norm_rect(f.bbox_sheet)
        for f in page_frames
        if f.kind == "block"
        and abs(f.bbox_sheet[2] - f.bbox_sheet[0]) > BLOCK_MIN_SIZE
        and abs(f.bbox_sheet[3] - f.bbox_sheet[1]) > BLOCK_MIN_SIZE
    )
    drawing = [_norm_rect(f.bbox_sheet) for f in page_frames if f.kind == "frame"]
    frame = (
        max(drawing, key=lambda r: ((r[2] - r[0]) * (r[3] - r[1]), r))
        if drawing
        else FRAME_A4_SHEET
    )
    segs = [
        (w.start[0], w.start[1], w.end[0], w.end[1]) for w in snapshot.wires if w.page_name == page
    ]

    # L001 symbol overlap
    for i in range(len(real)):
        for j in range(i + 1, len(real)):
            if _rects_overlap(_expand(extents[i], -6.0), _expand(extents[j], -6.0)):
                add(
                    "L001",
                    f"{real[i].refdes} and {real[j].refdes} overlap on sheet '{label}'.",
                    fix="Move the symbols apart so their bodies and pins do not overlap.",
                    refdes=(real[i].refdes, real[j].refdes),
                )

    # L002 part outside every block frame
    if blocks:
        for sym, ext in zip(real, extents, strict=True):
            if not any(_rect_contains_rect(b, ext) for b in blocks):
                add(
                    "L002",
                    f"{sym.refdes} is not fully inside a block frame on sheet '{label}'.",
                    fix="Move the part inside its functional block or resize the block.",
                    refdes=(sym.refdes,),
                )

    # L005 block frames overlap
    for i in range(len(blocks)):
        for j in range(i + 1, len(blocks)):
            if _rects_overlap(blocks[i], blocks[j]):
                add(
                    "L005",
                    f"Block frames overlap on sheet '{label}'.",
                    fix="Separate the functional block frames.",
                    metrics={"a": list(blocks[i]), "b": list(blocks[j])},
                )

    # L003 / L004 wires. The extent includes the pin stubs; shrinking it by 4 units
    # approximates the symbol body so a wire leaving its own pin is not flagged.
    for s in segs:
        if not (abs(s[0] - s[2]) < _EPS or abs(s[1] - s[3]) < _EPS):
            add(
                "L003",
                f"Wire segment {_fmt(s[0])},{_fmt(s[1])} -> {_fmt(s[2])},{_fmt(s[3])} on sheet "
                f"'{label}' is not orthogonal.",
                fix="Route schematic wires with horizontal and vertical segments only.",
                metrics={"segment": list(s)},
            )
        for sym, ext in zip(real, extents, strict=True):
            body = _expand(ext, -4.0)
            if body[0] > body[2] or body[1] > body[3]:
                continue
            for t in (0.3, 0.5, 0.7):
                px = s[0] + (s[2] - s[0]) * t
                py = s[1] + (s[3] - s[1]) * t
                if _rect_contains(body, px, py):
                    add(
                        "L004",
                        f"A wire crosses {sym.refdes} on sheet '{label}'.",
                        fix=f"Re-route the wire around {sym.refdes}.",
                        refdes=(sym.refdes,),
                        metrics={"segment": list(s)},
                    )
                    break

    # L010 dangling wire endpoints
    endpoint_count: dict[tuple[float, float], int] = {}
    for s in segs:
        for k in (_key(s[0], s[1]), _key(s[2], s[3])):
            endpoint_count[k] = endpoint_count.get(k, 0) + 1
    anchors: set[tuple[float, float]] = set()
    for sym in symbols:
        if sym.is_power_flag or sym.is_net_port or not sym.refdes or sym.refdes == "?":
            anchors.add(_key(sym.origin_x, sym.origin_y))
    for pin in snapshot.pins:
        if pin.page_name == page:
            anchors.add(_key(pin.x_sheet, pin.y_sheet))
    for lbl in snapshot.labels:
        if lbl.page_name == page:
            anchors.add(_key(lbl.x_sheet, lbl.y_sheet))

    def on_other_segment(idx: int, x: float, y: float) -> bool:
        for j, o in enumerate(segs):
            if j == idx:
                continue
            if abs(o[0] - x) < _TOUCH_EPS and abs(o[1] - y) < _TOUCH_EPS:
                continue
            if abs(o[2] - x) < _TOUCH_EPS and abs(o[3] - y) < _TOUCH_EPS:
                continue
            if _point_seg_dist(x, y, o) < _TOUCH_EPS:
                return True
        return False

    for idx, s in enumerate(segs):
        for x, y in ((s[0], s[1]), (s[2], s[3])):
            k = _key(x, y)
            if endpoint_count.get(k, 0) >= 2 or k in anchors or on_other_segment(idx, x, y):
                continue
            add(
                "L010",
                f"Wire endpoint {_fmt(x)},{_fmt(y)} on sheet '{label}' touches nothing.",
                fix="End the wire on a pin tip, another wire, a label or a flag.",
                metrics={"at_sheet": [k[0], k[1]]},
            )

    # L006 text on a part (anchor = left edge, vertical centre of the text box)
    for text in (t for t in snapshot.texts if t.page_name == page):
        tb = _norm_rect(text.bbox_sheet)
        tx, ty = tb[0], (tb[1] + tb[3]) / 2.0
        for sym, ext in zip(real, extents, strict=True):
            if _rect_contains(ext, tx, ty):
                add(
                    "L006",
                    f"Text '{text.text}' overlaps {sym.refdes} on sheet '{label}'.",
                    fix="Move the free text off the symbol.",
                    refdes=(sym.refdes,),
                )
                break

    # L009 net label on a part
    for lbl in (lb for lb in snapshot.labels if lb.page_name == page and lb.kind == "label"):
        for sym, ext in zip(real, extents, strict=True):
            inner = _expand(ext, -10.0)
            if (
                inner[0] <= inner[2]
                and inner[1] <= inner[3]
                and _rect_contains(inner, lbl.x_sheet, lbl.y_sheet)
            ):
                add(
                    "L009",
                    f"Label '{lbl.net or lbl.text}' sits on {sym.refdes} on sheet '{label}'.",
                    fix="Move the net label onto the wire, clear of the symbol.",
                    refdes=(sym.refdes,),
                    nets=(lbl.net or lbl.text,),
                )
                break

    # L007 outside the drawing frame
    for sym, ext in zip(real, extents, strict=True):
        if not _rect_contains_rect(frame, ext):
            add(
                "L007",
                f"{sym.refdes} is outside the drawing frame on sheet '{label}'.",
                fix="Move the part inside the drawing frame.",
                refdes=(sym.refdes,),
            )

    # L008 grid alignment
    for sym in real:
        if _off_grid(sym.origin_x) or _off_grid(sym.origin_y):
            add(
                "L008",
                f"{sym.refdes} origin {_fmt(sym.origin_x)},{_fmt(sym.origin_y)} on sheet "
                f"'{label}' is off the 10 mil grid.",
                fix="Snap the part origin to the 10 mil grid.",
                refdes=(sym.refdes,),
            )

    score = max(0, 100 - weights)
    return findings, score, {"sheet": label, "parts": len(real), "wires": len(segs), "score": score}


def run_layout_lint(snapshot: SchematicLayoutSnapshot) -> ElectricalCheck:
    """Schematic readability lint ``L001``-``L010`` with the 0-100 layout score."""
    pages = _page_order(snapshot) if isinstance(snapshot, SchematicLayoutSnapshot) else []
    if not pages:
        return ElectricalCheck("lint", stats={"sheets": []}, score=0)
    findings: list[GateFinding] = []
    sheets: list[dict[str, Any]] = []
    for page in pages:
        page_findings, _score, stats = _lint_page(snapshot, page)
        findings.extend(page_findings)
        sheets.append(stats)
    mean = sum(s["score"] for s in sheets) / len(sheets)
    score = int(math.floor(mean + 0.5))
    return ElectricalCheck("lint", findings=findings, stats={"sheets": sheets}, score=score)


# ---------------------------------------------------------------------------
# Netlist audit bundle
# ---------------------------------------------------------------------------

AUDIT_RUBRIC: tuple[str, ...] = (
    "Recompute the expected net groups from spec.parts yourself (pin number -> net name). "
    "Treat mechanical.diff only as a cross-check of your own work, never as the answer.",
    "For every net name on either side the set of 'REF.pin' must be identical. A net present "
    "on one side only, or a pin missing/extra on a shared net, is NET_DIFF (error).",
    "A pin sits on exactly one net. The same REF.pin on two built nets is BUILT_PIN_TWICE; "
    "two spec nets claiming one pin is PIN_TWICE. Both are errors.",
    "A pin whose spec net is NC/DNC* must not appear on another built net, and a pin with a "
    "real spec net must not land on an NC net: NC_VIOLATION (error).",
    "Every net named in spec.powers must exist in built with flags >= 1: POWER_FLAG_MISSING.",
    "Every pin mapped in spec.parts must exist in built (nets or unconnected); a vanished pin "
    "means the symbol lacks it: PIN_MISSING (error).",
    "built.unconnected must be empty; a floating pin is an error even if no net names it.",
    "mechanical.netcheck.match must be true with an empty issues list; otherwise PCB_MISMATCH.",
    "Advisory only (warn): a single-pin net without power flag, an auto-named net, a "
    "supply-looking net without power flag, a part whose mapped pins all sit on one net, or a "
    "spec that expects more than the built netlist can show.",
    "If the package contradicts itself (a spec net absent from built while mechanical.ok is "
    "true, counts that do not add up) report TAMPERED_OR_BROKEN_PACKAGE (error).",
    "Report only what the package proves. Never invent parts, pads, nets or values.",
)

VERDICT_SCHEMA: dict[str, Any] = {
    "output": "one JSON object, no prose and no markdown fence",
    "shape": {
        "ok": 'boolean, true only when no finding has severity "error"',
        "summary": "one sentence: what you checked and what you found",
        "findings": [
            {
                "severity": "error | warn",
                "code": (
                    "NET_DIFF | PIN_TWICE | BUILT_PIN_TWICE | NC_VIOLATION | PIN_MISSING | "
                    "POWER_FLAG_MISSING | PCB_MISMATCH | SINGLE_PIN_NET | AUTO_NET | SHORT | "
                    "TAMPERED_OR_BROKEN_PACKAGE"
                ),
                "net": "net name or null",
                "pins": ["R1.2"],
                "msg": "what is wrong, with the evidence",
                "fix": "the exact design.json change that fixes it",
            }
        ],
    },
    "rule": 'ok = no finding has severity "error". Warnings never change ok.',
}


def _pins_on_two_nets(pin_to_nets: Mapping[str, list[str]]) -> list[dict[str, Any]]:
    return [
        {"pin": pin, "nets": sorted(nets)}
        for pin, nets in sorted(pin_to_nets.items())
        if len(nets) > 1
    ]


def build_netlist_audit_bundle(
    schematic: SchematicLayoutSnapshot | Mapping[str, Mapping[str, Any]] | None = None,
    pcb_board: BoardGeometry | None = None,
    *,
    design: Mapping[str, Any] | None = None,
    netlist: Mapping[str, Mapping[str, Any]] | None = None,
    pcb_netlist: Mapping[str, Mapping[str, Any]] | None = None,
    board: BoardGeometry | None = None,
) -> dict[str, Any]:
    """Context-free ``eprj3-netlist-audit/1`` package for an independent reviewer.

    ``spec`` is what the design asked for, ``built`` what the schematic connects,
    ``mechanical`` the tool's own diff (evidence, not authority), ``rubric`` the
    reviewer checklist and ``verdictSchema`` the expected answer shape.
    """
    if pcb_board is None:
        pcb_board = board
    if isinstance(schematic, Mapping) and netlist is None:
        netlist = schematic
        schematic = None
    sch = _schematic_view(
        schematic if isinstance(schematic, SchematicLayoutSnapshot) else None, netlist
    )
    pcb = _pcb_view(pcb_board, pcb_netlist)
    d = _normalize_design(design)
    sheets = sch.sheets if sch else []

    # spec
    spec_groups: dict[str, set[str]] = {}
    spec_pin_nets: dict[str, list[str]] = {}
    spec_pin_net: dict[str, str] = {}
    spec_part_pins: dict[str, list[str]] = {}
    if d is not None:
        for part in d.parts:
            for num, net in part.pins.items():
                pin = f"{part.ref}.{num}"
                spec_groups.setdefault(net, set()).add(pin)
                nets = spec_pin_nets.setdefault(pin, [])
                if net not in nets:
                    nets.append(net)
                spec_pin_net.setdefault(pin, net)
                spec_part_pins.setdefault(part.ref, []).append(num)

    # built (merged across sheets; net names are global)
    groups: dict[str, dict[str, Any]] = {}
    built_pin_nets: dict[str, list[str]] = {}
    unconnected: list[dict[str, Any]] = []
    for sheet in sheets:
        for name, net in sheet.nets.items():
            g = groups.setdefault(name, {"pins": set(), "flags": 0, "sheets": set()})
            g["flags"] += net.flags
            g["sheets"].add(sheet.label)
            for p in net.pins:
                if p.ref == "?":
                    continue
                pin = f"{p.ref}.{p.num}"
                g["pins"].add(pin)
                nets = built_pin_nets.setdefault(pin, [])
                if name not in nets:
                    nets.append(name)
        for u in sheet.unconnected:
            unconnected.append({"pin": f"{u.ref}.{u.num}", "name": u.name, "where": sheet.label})
    unconnected.sort(key=lambda e: (e["pin"], e["where"]))

    # mechanical
    unused = (d.no_connect_pins() if d else set()) | (sch.no_connect if sch else set())
    if sch is not None and pcb is not None:
        nc_findings, nc_issues, nc_summary = _netcheck(sch, pcb, d)
        netcheck: dict[str, Any] = {
            "match": not nc_findings,
            "summary": nc_summary,
            "issues": nc_issues,
        }
    else:
        netcheck = {
            "match": False,
            "summary": {"schematic": None, "pcb": [], "unconnected": len(unconnected)},
            "issues": [],
            "skipped": "schematic and PCB netlists are both required",
        }

    diff: dict[str, Any] | None = None
    missing: list[dict[str, Any]] = []
    nc_viol: list[dict[str, str]] = []
    if d is not None:
        diff_nets: list[dict[str, Any]] = []
        for name in sorted(set(spec_groups) | set(groups)):
            want = spec_groups.get(name, set())
            have = set(groups.get(name, {}).get("pins", set()))
            if NC_NET_RE.match(name):
                have |= {e["pin"] for e in unconnected if e["pin"] in want}
            miss = sorted(want - have)
            extra = sorted(have - want)
            if miss or extra:
                diff_nets.append(
                    {
                        "name": name,
                        "spec": sorted(want),
                        "built": sorted(have),
                        "missing": miss,
                        "extra": extra,
                    }
                )
        diff = {"ok": not diff_nets, "nets": diff_nets}
        present = set(built_pin_nets) | {e["pin"] for e in unconnected}
        for ref, nums in spec_part_pins.items():
            for num in nums:
                pin = f"{ref}.{num}"
                if pin not in present:
                    missing.append({"pin": pin, "net": spec_pin_net.get(pin)})
        missing.sort(key=lambda e: e["pin"])
        for pin, spec_net in spec_pin_net.items():
            for built_net in built_pin_nets.get(pin, []):
                if bool(NC_NET_RE.match(spec_net)) != bool(NC_NET_RE.match(built_net)):
                    nc_viol.append({"pin": pin, "specNet": spec_net, "builtNet": built_net})
        nc_viol.sort(key=lambda e: (e["pin"], e["builtNet"]))
    twist_spec = _pins_on_two_nets(spec_pin_nets) if d is not None else []
    twist_built = _pins_on_two_nets(built_pin_nets)

    suspicions: list[dict[str, Any]] = []
    for name in sorted(groups):
        g = groups[name]
        pins = sorted(g["pins"])
        nc = bool(NC_NET_RE.match(name))
        rail = bool(POWER_ISH_RE.match(name))
        if len(pins) == 1 and not nc and not rail and not g["flags"]:
            suspicions.append(
                {
                    "severity": "warn",
                    "code": "SINGLE_PIN_NET",
                    "net": name,
                    "pins": pins,
                    "msg": f"net '{name}' has one pin (dead end)",
                }
            )
        if AUTO_NET_RE.match(name):
            suspicions.append(
                {
                    "severity": "warn",
                    "code": "AUTO_NET",
                    "net": name,
                    "pins": pins,
                    "msg": f"net '{name}' is auto-named; nothing labels it",
                }
            )
        if rail and not g["flags"]:
            suspicions.append(
                {
                    "severity": "warn",
                    "code": "POWER_FLAG_MISSING",
                    "net": name,
                    "pins": pins,
                    "msg": f"supply-looking net '{name}' has no power flag",
                }
            )
    nets_by_ref: dict[str, set[str]] = {}
    for name, g in groups.items():
        for pin in g["pins"]:
            nets_by_ref.setdefault(pin.split(".", 1)[0], set()).add(name)
    for ref in sorted(nets_by_ref):
        nets = nets_by_ref[ref]
        if len(nets) != 1:
            continue
        (net,) = tuple(nets)
        if NC_NET_RE.match(net) or _CONNECTOR_REF_RE.match(ref):
            continue
        part = d.part(ref) if d else None
        if part is not None and part.bridge_ok:
            continue
        mapped = spec_part_pins.get(ref, [])
        if len(mapped) < 2:
            continue
        suspicions.append(
            {
                "severity": "warn",
                "code": "SHORT",
                "net": net,
                "pins": sorted(f"{ref}.{n}" for n in mapped),
                "msg": f"every mapped pin of {ref} sits on '{net}'; the part is shorted",
            }
        )

    mechanical_ok = (
        bool(netcheck["match"])
        and all(e["pin"] in unused for e in unconnected)
        and not twist_built
        and (
            d is None
            or (diff is not None and diff["ok"] and not missing and not twist_spec and not nc_viol)
        )
    )

    spec: dict[str, Any] | None = None
    if d is not None:
        spec = {
            "name": d.name,
            "powers": dict(sorted(d.powers.items())),
            "parts": [
                {
                    "id": p.id,
                    "ref": p.ref,
                    "symbol": p.symbol,
                    "value": p.value,
                    "pins": dict(p.pins),
                }
                for p in d.parts
            ],
            "expect": d.expect,
        }
    name = (
        (d.name if d else "")
        or (sch.name if sch else "")
        or (pcb_board.name if isinstance(pcb_board, BoardGeometry) else "")
    )
    pcb_nets: dict[str, list[str]] = {}
    if pcb is not None:
        for ref, num, net in pcb.pads:
            if net:
                pcb_nets.setdefault(net, []).append(f"{ref}.{num}")
    return {
        "schema": AUDIT_BUNDLE_SCHEMA,
        "project": {"name": name or "project", "designAvailable": d is not None},
        "spec": spec,
        "built": {
            "sheets": [
                {
                    "sheet": s.label,
                    "pins": s.pin_count,
                    "nets": len(s.nets),
                    "unconnected": len(s.unconnected),
                }
                for s in sheets
            ],
            "nets": [
                {
                    "name": n,
                    "pins": sorted(groups[n]["pins"]),
                    "flags": groups[n]["flags"],
                    "sheets": sorted(groups[n]["sheets"]),
                }
                for n in sorted(groups)
            ],
            "unconnected": unconnected,
            "pcb": (
                [
                    {
                        "pcb": pcb.name,
                        "nets": [
                            {"name": n, "pads": sorted(pcb_nets[n])} for n in sorted(pcb_nets)
                        ],
                    }
                ]
                if pcb is not None
                else []
            ),
        },
        "mechanical": {
            "ok": mechanical_ok,
            "specAvailable": d is not None,
            "netcheck": netcheck,
            "diff": diff,
            "missingPins": missing,
            "pinTwice": {"spec": twist_spec, "built": twist_built},
            "ncViolations": nc_viol,
            "suspicions": suspicions,
        },
        "rubric": list(AUDIT_RUBRIC),
        "verdictSchema": VERDICT_SCHEMA,
    }


# ---------------------------------------------------------------------------
# Gate entry point
# ---------------------------------------------------------------------------


def run_electrical_audit(
    snapshot: SchematicLayoutSnapshot | None = None,
    pcb_board: BoardGeometry | None = None,
    *,
    netlist: Mapping[str, Mapping[str, Any]] | None = None,
    pcb_netlist: Mapping[str, Mapping[str, Any]] | None = None,
    design: Mapping[str, Any] | None = None,
    strict: bool = False,
    min_score: float | None = None,
    include_bundle: bool = True,
    # Older keyword spellings kept for existing call sites.
    schematic: SchematicLayoutSnapshot | None = None,
    board: BoardGeometry | None = None,
    min_layout_score: float | None = None,
    include_audit_bundle: bool | None = None,
) -> ElectricalGateReport:
    """Run the ``electrical`` gate and return the shared ``GateReport`` dict.

    ERC runs on the schematic (snapshot or plain ``netlist``). When a PCB side is
    available the pin-level netcheck runs and ERC's own ``E005``/``E006`` PCB
    comparison is turned off, so the same pad is not reported twice. Layout lint
    runs when a snapshot with geometry is given; its score is ``summary.score``.
    ``strict`` promotes every warning (reference ``--strict``). ``min_score`` is
    recorded in the summary; ``gate_findings.exit_code(report, min_score=...)``
    applies it.
    """
    if snapshot is None:
        snapshot = schematic
    if pcb_board is None:
        pcb_board = board
    if min_score is None and min_layout_score:
        min_score = float(min_layout_score)
    if include_audit_bundle is not None:
        include_bundle = bool(include_audit_bundle)

    sch = _schematic_view(snapshot, netlist)
    if sch is None:
        return ElectricalGateReport(
            not_runnable_report(
                GATE_NAME,
                "No schematic pins or netlist found; the electrical gate needs a schematic.",
                scope=SCOPE,
            )
        )
    pcb = _pcb_view(pcb_board, pcb_netlist)
    d = _normalize_design(design)

    report = GateReport(GATE_NAME, scope=SCOPE, strict=strict)
    erc_findings, erc_stats = _erc_findings(sch, pcb, d, check_pcb=False)
    report.extend(erc_findings)
    erc_errors = sum(1 for f in erc_findings if f.severity == "error")
    erc_warnings = sum(1 for f in erc_findings if f.severity == "warning")

    netcheck_info: dict[str, Any] = {"ran": False}
    if pcb is not None:
        nc_findings, _issues, nc_summary = _netcheck(sch, pcb, d)
        report.extend(nc_findings)
        netcheck_info = {
            "ran": True,
            "match": not nc_findings,
            "issues": len(nc_findings),
            **nc_summary,
        }

    has_geometry = isinstance(snapshot, SchematicLayoutSnapshot) and bool(
        snapshot.symbols or snapshot.wires
    )
    lint_info: dict[str, Any] = {"ran": False}
    score: int | None = None
    if has_geometry:
        lint = run_layout_lint(snapshot)  # type: ignore[arg-type]
        report.extend(lint.findings)
        score = lint.score
        lint_info = {"ran": True, "score": score, "sheets": lint.stats.get("sheets", [])}

    summary: dict[str, Any] = {
        "erc_errors": erc_errors,
        "erc_warnings": erc_warnings,
        "nets": erc_stats["nets"],
        "sheets": len(sch.sheets),
        "design_checked": d is not None,
        "netcheck_ran": pcb is not None,
        "lint_ran": has_geometry,
    }
    if score is not None:
        summary["score"] = score
        summary["layout_score"] = score
    if min_score is not None:
        summary["min_score"] = float(min_score)
        summary["score_ok"] = score is not None and score >= float(min_score)
    report.summary(**summary)
    extra: dict[str, Any] = {
        "erc": erc_stats,
        "netcheck": netcheck_info,
        "layout": lint_info,
    }
    if include_bundle:
        extra["bundle"] = build_netlist_audit_bundle(
            snapshot, pcb_board, design=design, netlist=netlist, pcb_netlist=pcb_netlist
        )
    report.set_extra(**extra)
    return ElectricalGateReport(report.build())


# Older names kept for existing call sites.
run_schematic_erc = run_erc
run_schematic_layout_lint = run_layout_lint


__all__ = [
    "AUDIT_BUNDLE_SCHEMA",
    "AUDIT_RUBRIC",
    "ERC_RULES",
    "GATE_NAME",
    "LINT_RULES",
    "NETCHECK_CODES",
    "SCOPE",
    "VERDICT_SCHEMA",
    "ElectricalCheck",
    "ElectricalGateReport",
    "build_netlist_audit_bundle",
    "run_electrical_audit",
    "run_erc",
    "run_layout_lint",
    "run_netcheck",
    "run_schematic_erc",
    "run_schematic_layout_lint",
]
