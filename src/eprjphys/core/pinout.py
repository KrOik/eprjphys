"""Universal project schematic pinout & netlist IR with KV-cache canonicalization.

Design goals (aligned with JLCEDA-MCP efficiency & KV-cache prefix stability):
1. Universal net extraction: never discards non-power signals — captures power,
   ground, differential pairs, communication/clock buses, general logic signals,
   unnamed/auto-generated nets, single-pin nets, and unconnected/NC pins.
2. Byte-identical canonical serialization: zero volatile fields (no timestamps,
   no elapsed_ms, no random UUIDs) in the primary payload; natural-order sorting
   for designators (``U1 < U2 < U10``), pins (``1 < 2 < 10``, ``A1 < A2 < B1``),
   and networks.
3. Canonical identities for exports. The model-facing index omits them and
   supports scoped page, component, net and pin reads with bounded row sizes.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal

SCHEMA_VERSION: str = "eprjphys/pinout/v1"

NetClass = Literal["ground", "power", "diff_pair", "bus_signal", "signal", "auto_net"]
UnconnectedReason = Literal["no_net", "nc_mark", "single_pin_net"]

_NET_CLASS_RANK: dict[str, int] = {
    "ground": 0,
    "power": 1,
    "diff_pair": 2,
    "bus_signal": 3,
    "signal": 4,
    "auto_net": 5,
}

_NATURAL_CHUNK_RE = re.compile(r"(\d+)")

_AUTO_NET_RE = re.compile(
    r"^(?:\$\d*[Nn]\d+|NET_AUTO_|unconnected-|N\$|__AUTO_NET_)",
    re.I,
)
_GND_NET_RE = re.compile(
    r"^(?:[ADP]?GND(?:_|\b|$)\w*|GND\w*|VSS\w*|AGND\w*|DGND\w*|PGND\w*|COM)$",
    re.I,
)
_POWER_NET_RE = re.compile(
    r"^(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE|BAT|USB)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)\w*"
    r"|P\d+V\d*\w*"
    r"|SYS_\d+V\w*)",
    re.I,
)
_BUS_SIGNAL_RE = re.compile(
    r"(?:SPI|I2C|SDA|SCL|UART|USART|TXD|RXD|CAN[HL]?|USB|MIPI|PCIE|HDMI|ETH|RGMII|RMII|"
    r"SDIO|MMC|MDIO|MDC|QSPI|OSPI|DDR|LPDDR|DQ\d+|DQS|CLK|SCLK|MCLK|BCLK|LRCLK|SWDIO|SWCLK|"
    r"JTAG|TDI|TDO|TMS|TCK|NRST|RESET|INT\d*|PWM\d*|ADC\d*|DAC\d*|I2S|CSI|DSI|LVDS|SERDES)",
    re.I,
)
_DIFF_SUFFIX_PAIRS: tuple[tuple[str, str], ...] = (
    ("_P", "_N"),
    ("_DP", "_DN"),
    ("_POS", "_NEG"),
    ("_H", "_L"),
    ("+", "-"),
    ("DP", "DM"),
    ("TXP", "TXN"),
    ("RXP", "RXN"),
)


@lru_cache(maxsize=16384)
def natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Deterministic natural sort key: ``U2 < U10``, ``A2 < A10``, ``1 < 2 < 10``."""
    parts = _NATURAL_CHUNK_RE.split(text.strip())
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.upper()))
    return tuple(key)


def is_auto_named_net(net: str) -> bool:
    """Return True if ``net`` is an EDA auto-generated/unnamed wire net."""
    return bool(_AUTO_NET_RE.match(net.strip()))


def classify_universal_net(net: str, *, is_diff_pair: bool = False) -> NetClass:
    """Classify any electrical net into a stable universal taxonomy."""
    clean = net.strip()
    if not clean or is_auto_named_net(clean):
        return "auto_net"
    if _GND_NET_RE.match(clean):
        return "ground"
    if _POWER_NET_RE.match(clean):
        return "power"
    if is_diff_pair:
        return "diff_pair"
    if _BUS_SIGNAL_RE.search(clean):
        return "bus_signal"
    return "signal"


def detect_diff_pairs(net_names: Iterable[str]) -> dict[str, str]:
    """Return bidirectional ``{net: mate}`` map for differential pairs found in ``net_names``."""
    clean_set = {n.strip() for n in net_names if n and n.strip()}
    upper_to_orig: dict[str, str] = {}
    for name in sorted(clean_set, key=natural_sort_key):
        upper_to_orig.setdefault(name.upper(), name)

    mates: dict[str, str] = {}
    for name in sorted(clean_set, key=natural_sort_key):
        if name in mates or is_auto_named_net(name):
            continue
        u = name.upper()
        for pos_suf, neg_suf in _DIFF_SUFFIX_PAIRS:
            if u.endswith(pos_suf) and len(u) > len(pos_suf):
                stem = u[: -len(pos_suf)]
                mate_upper = stem + neg_suf
                mate = upper_to_orig.get(mate_upper)
                if mate and mate != name and mate not in mates:
                    mates[name] = mate
                    mates[mate] = name
                    break
    return mates


@dataclass(frozen=True, slots=True)
class PinRecord:
    """Single canonical pin record belonging to a project component."""

    designator: str
    pin_number: str
    pin_name: str = ""
    electrical_type: str = "unspecified"
    net: str = ""
    net_class: NetClass | Literal["unconnected"] = "unconnected"
    page_title: str = ""
    symbol: str = ""
    footprint: str = ""
    value: str = ""
    part_id: str = ""
    no_connect: bool = False

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "designator": self.designator,
            "pin": self.pin_number,
            "net": self.net,
            "net_class": self.net_class,
        }
        if self.pin_name:
            out["pin_name"] = self.pin_name
        if self.electrical_type and self.electrical_type != "unspecified":
            out["electrical_type"] = self.electrical_type
        if self.page_title:
            out["page"] = self.page_title
        if self.no_connect:
            out["no_connect"] = True
        return out


@dataclass(frozen=True, slots=True)
class ComponentPinout:
    """Aggregated component entry with naturally ordered pins."""

    designator: str
    symbol: str = ""
    footprint: str = ""
    value: str = ""
    pages: tuple[str, ...] = ()
    pins: tuple[PinRecord, ...] = ()
    device: dict[str, str] = field(default_factory=dict, hash=False)

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "designator": self.designator,
            "pin_count": len(self.pins),
            "pins": [p.to_compact_dict() for p in self.pins],
        }
        if self.symbol:
            out["symbol"] = self.symbol
        if self.footprint:
            out["footprint"] = self.footprint
        if self.value:
            out["value"] = self.value
        if self.pages:
            out["pages"] = list(self.pages)
        return out


@dataclass(frozen=True, slots=True)
class NetEndpoint:
    """Single pin endpoint attached to a network."""

    designator: str
    pin_number: str
    pin_name: str = ""
    electrical_type: str = "unspecified"

    def token(self) -> str:
        return f"{self.designator}.{self.pin_number}"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "designator": self.designator,
            "pin": self.pin_number,
        }
        if self.pin_name:
            out["pin_name"] = self.pin_name
        if self.electrical_type and self.electrical_type != "unspecified":
            out["electrical_type"] = self.electrical_type
        return out


@dataclass(frozen=True, slots=True)
class NetGroup:
    """Universal network group connecting one or more component pins."""

    net: str
    net_class: NetClass
    is_auto_named: bool
    pins: tuple[NetEndpoint, ...]
    diff_mate: str | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "net": self.net,
            "net_class": self.net_class,
            "pin_count": len(self.pins),
            "endpoints": [p.token() for p in self.pins],
        }
        if self.is_auto_named:
            out["is_auto_named"] = True
        if self.diff_mate:
            out["diff_mate"] = self.diff_mate
        return out


@dataclass(frozen=True, slots=True)
class UnconnectedPin:
    """Unconnected, explicitly NC-marked, or single-pin floating endpoint."""

    designator: str
    pin_number: str
    pin_name: str = ""
    electrical_type: str = "unspecified"
    reason: UnconnectedReason = "no_net"
    net: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "designator": self.designator,
            "pin": self.pin_number,
            "reason": self.reason,
        }
        if self.pin_name:
            out["pin_name"] = self.pin_name
        if self.net:
            out["net"] = self.net
        return out


PIN_CSV_COLUMNS = "designator pin net pin_name electrical_type net_class footprint value page"


def pin_csv_row(p: PinRecord):
    return [
        p.designator,
        p.pin_number,
        p.net,
        p.pin_name,
        p.electrical_type,
        p.net_class,
        p.footprint,
        p.value,
        p.page_title,
    ]


def pin_rows_csv(rows: Iterable[list[str]], *, columns: list[str] | None = None) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns if columns is not None else PIN_CSV_COLUMNS.split())
    writer.writerows(rows)
    return buf.getvalue()


@dataclass(frozen=True, slots=True)
class ProjectPinNetlist:
    """Canonical, volatile-free project pinout & universal netlist snapshot."""

    project_name: str
    source_kind: str
    components: tuple[ComponentPinout, ...] = ()
    nets: tuple[NetGroup, ...] = ()
    unconnected_pins: tuple[UnconnectedPin, ...] = ()
    pages: tuple[str, ...] = ()
    parse_warnings: tuple[str, ...] = ()
    pcb_parity: dict[str, Any] | None = None
    content_hash: str = field(default="")
    net_aliases: dict[str, str] = field(default_factory=dict)
    # Keep noncanonical occurrences for parity. A directory's preferred row
    # cannot by itself establish a unique terminal for an electrical check.
    duplicate_pins: tuple[PinRecord, ...] = ()

    def pinout_ref(self) -> str:
        return f"pin_{self.content_hash[:12]}"

    def total_pins(self) -> int:
        return sum(len(c.pins) for c in self.components)

    def net_class_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for ng in self.nets:
            counts[ng.net_class] = counts.get(ng.net_class, 0) + 1
        return {k: counts[k] for k in sorted(counts, key=lambda c: _NET_CLASS_RANK.get(c, 99))}

    def project_digest(self) -> dict[str, Any]:
        """Immutable KV-cache prefix block shared byte-for-byte across queries."""
        digest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "pinout_ref": self.pinout_ref(),
            "content_hash": self.content_hash,
            "project_name": self.project_name,
            "source_kind": self.source_kind,
            "counts": {
                "components": len(self.components),
                "pins": self.total_pins(),
                "nets": len(self.nets),
                "unconnected_pins": len(self.unconnected_pins),
                "pages": len(self.pages),
            },
            "net_classes": self.net_class_counts(),
        }
        if self.pages:
            digest["pages"] = list(self.pages)
        return digest

    def iter_pins(self, *, include_duplicates: bool = False) -> list[PinRecord]:
        rows: list[PinRecord] = []
        for comp in self.components:
            rows.extend(comp.pins)
        if include_duplicates:
            rows.extend(self.duplicate_pins)
        return rows

    def to_csv(
        self,
        *,
        pins: Sequence[PinRecord] | None = None,
    ) -> str:
        """Export deterministic RFC-4180 LF CSV compatible with JLCEDA-MCP column aliases."""
        rows = pins if pins is not None else self.iter_pins()
        return pin_rows_csv(pin_csv_row(p) for p in rows)

    def to_canonical_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "project_digest": self.project_digest(),
            "components": [c.to_compact_dict() for c in self.components],
            "nets": [n.to_compact_dict() for n in self.nets],
            "unconnected_pins": [u.to_dict() for u in self.unconnected_pins],
        }
        if self.pcb_parity is not None:
            out["pcb_parity"] = self.pcb_parity
        if self.parse_warnings:
            out["parse_warnings"] = list(self.parse_warnings)
        return out


def build_project_pin_netlist(
    raw_pins: Iterable[PinRecord],
    *,
    project_name: str,
    source_kind: str,
    pages: Iterable[str] = (),
    parse_warnings: Iterable[str] = (),
    pcb_parity: dict[str, Any] | None = None,
    devices: dict[str, dict[str, str]] | None = None,
    separate_pages: bool = False,
    net_aliases: dict[str, str] | None = None,
) -> ProjectPinNetlist:
    """Normalize, classify, sort, deduplicate, and content-hash raw pin records."""
    # The project netlist has one electrical endpoint per designator and pin.
    # A page directory instead preserves an occurrence on each sheet.
    by_key: dict[tuple[str, str, str], PinRecord] = {}
    duplicate_pins: list[PinRecord] = []
    for rec in raw_pins:
        des = rec.designator.strip()
        pin = rec.pin_number.strip()
        if not des or not pin:
            continue
        key = (des, pin, rec.page_title.strip() if separate_pages else "")
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = rec
            continue
        # Prefer record that has a net, then pin_name, then footprint/value.
        score_prev = (
            bool(prev.net.strip()),
            bool(prev.pin_name.strip()),
            bool(prev.footprint.strip()),
            bool(prev.value.strip()),
        )
        score_new = (
            bool(rec.net.strip()),
            bool(rec.pin_name.strip()),
            bool(rec.footprint.strip()),
            bool(rec.value.strip()),
        )
        duplicate_pins.append(prev if score_new > score_prev else rec)
        if score_new > score_prev:
            by_key[key] = PinRecord(
                designator=des,
                pin_number=pin,
                pin_name=rec.pin_name.strip() or prev.pin_name.strip(),
                electrical_type=rec.electrical_type or prev.electrical_type,
                net=rec.net.strip() or prev.net.strip(),
                net_class=rec.net_class,
                page_title=rec.page_title.strip() or prev.page_title.strip(),
                symbol=rec.symbol.strip() or prev.symbol.strip(),
                footprint=rec.footprint.strip() or prev.footprint.strip(),
                value=rec.value.strip() or prev.value.strip(),
                part_id=rec.part_id.strip() or prev.part_id.strip(),
                no_connect=rec.no_connect or prev.no_connect,
            )

    all_net_names = {r.net.strip() for r in by_key.values() if r.net.strip()}
    diff_mates = detect_diff_pairs(all_net_names)

    # Re-classify every pin with universal net taxonomy.
    classified_pins: list[PinRecord] = []
    for rec in by_key.values():
        net_clean = rec.net.strip()
        if net_clean:
            ncls: NetClass | Literal["unconnected"] = classify_universal_net(
                net_clean,
                is_diff_pair=net_clean in diff_mates,
            )
        else:
            ncls = "unconnected"
        classified_pins.append(
            PinRecord(
                designator=rec.designator.strip(),
                pin_number=rec.pin_number.strip(),
                pin_name=rec.pin_name.strip(),
                electrical_type=(rec.electrical_type or "unspecified").strip().lower(),
                net=net_clean,
                net_class=ncls,
                page_title=rec.page_title.strip(),
                symbol=rec.symbol.strip(),
                footprint=rec.footprint.strip(),
                value=rec.value.strip(),
                part_id=rec.part_id.strip(),
                no_connect=bool(rec.no_connect),
            )
        )

    # Group components in natural designator & pin order.
    comp_map: dict[str, list[PinRecord]] = {}
    for p in classified_pins:
        comp_map.setdefault(p.designator, []).append(p)

    components: list[ComponentPinout] = []
    for des in sorted(comp_map, key=natural_sort_key):
        pins_sorted = tuple(
            sorted(comp_map[des], key=lambda item: natural_sort_key(item.pin_number))
        )
        symbol = next((p.symbol for p in pins_sorted if p.symbol), "")
        footprint = next((p.footprint for p in pins_sorted if p.footprint), "")
        value = next((p.value for p in pins_sorted if p.value), "")
        comp_pages = tuple(sorted({p.page_title for p in pins_sorted if p.page_title}))
        components.append(
            ComponentPinout(
                designator=des,
                symbol=symbol,
                footprint=footprint,
                value=value,
                pages=comp_pages,
                pins=pins_sorted,
                device=(devices or {}).get(des, {}),
            )
        )

    # Group nets universally.
    net_map: dict[str, list[NetEndpoint]] = {}
    for comp in components:
        for p in comp.pins:
            if p.net:
                net_map.setdefault(p.net, []).append(
                    NetEndpoint(
                        designator=p.designator,
                        pin_number=p.pin_number,
                        pin_name=p.pin_name,
                        electrical_type=p.electrical_type,
                    )
                )

    nets: list[NetGroup] = []
    for net_name in net_map:
        endpoints = tuple(
            sorted(
                net_map[net_name],
                key=lambda ep: (natural_sort_key(ep.designator), natural_sort_key(ep.pin_number)),
            )
        )
        ncls_net = classify_universal_net(net_name, is_diff_pair=net_name in diff_mates)
        nets.append(
            NetGroup(
                net=net_name,
                net_class=ncls_net,
                is_auto_named=is_auto_named_net(net_name),
                pins=endpoints,
                diff_mate=diff_mates.get(net_name),
            )
        )
    nets.sort(
        key=lambda ng: (
            _NET_CLASS_RANK.get(ng.net_class, 99),
            natural_sort_key(ng.net),
        )
    )

    # Unconnected, NC-marked, and single-pin nets.
    single_pin_nets = {ng.net for ng in nets if len(ng.pins) == 1}
    unconnected: list[UnconnectedPin] = []
    for comp in components:
        for p in comp.pins:
            if not p.net:
                unconnected.append(
                    UnconnectedPin(
                        designator=p.designator,
                        pin_number=p.pin_number,
                        pin_name=p.pin_name,
                        electrical_type=p.electrical_type,
                        reason="nc_mark" if p.no_connect else "no_net",
                    )
                )
            elif p.net in single_pin_nets:
                unconnected.append(
                    UnconnectedPin(
                        designator=p.designator,
                        pin_number=p.pin_number,
                        pin_name=p.pin_name,
                        electrical_type=p.electrical_type,
                        reason="single_pin_net",
                        net=p.net,
                    )
                )

    unique_pages = tuple(
        sorted(
            {pg.strip() for pg in pages if pg and pg.strip()}
            | {p.page_title for c in components for p in c.pins if p.page_title}
        )
    )
    unique_warnings = tuple(sorted({w.strip() for w in parse_warnings if w and w.strip()}))

    # Deterministic content hash over normalized pin rows + project name + source kind.
    hash_payload = {
        "schema_version": SCHEMA_VERSION,
        "project_name": project_name.strip(),
        "source_kind": source_kind.strip(),
        "pins": [
            [p.designator, p.pin_number, p.pin_name, p.electrical_type, p.net, p.footprint, p.value]
            for c in components
            for p in c.pins
        ],
    }
    if devices:
        hash_payload["devices"] = {c.designator: c.device for c in components if c.device}
    if net_aliases:
        hash_payload["net_aliases"] = net_aliases
    if duplicate_pins:
        hash_payload["duplicate_pins"] = sorted(
            (p.designator, p.pin_number, p.net, p.no_connect) for p in duplicate_pins
        )
    canonical_bytes = json.dumps(
        hash_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    content_hash = hashlib.sha256(canonical_bytes).hexdigest()[:16]

    return ProjectPinNetlist(
        project_name=project_name.strip() or "project",
        source_kind=source_kind.strip() or "unknown",
        components=tuple(components),
        nets=tuple(nets),
        unconnected_pins=tuple(unconnected),
        pages=unique_pages,
        parse_warnings=unique_warnings,
        pcb_parity=pcb_parity,
        content_hash=content_hash,
        net_aliases=dict(net_aliases or {}),
        duplicate_pins=tuple(duplicate_pins),
    )


def slice_pinout(
    netlist: ProjectPinNetlist,
    *,
    designators: Sequence[str] | None = None,
    nets: Sequence[str] | None = None,
    net_class: str | None = None,
    pages: Sequence[str] | None = None,
    offset: int = 0,
    limit: int = 200,
    fmt: Literal["compact_json", "csv"] = "compact_json",
    include_unconnected: bool = True,
) -> dict[str, Any]:
    """Return a KV-cache-friendly scoped slice preserving the immutable ``project_digest``."""
    des_filter = {d.strip().upper() for d in (designators or ()) if d and d.strip()}
    net_filter = {n.strip().upper() for n in (nets or ()) if n and n.strip()}
    page_filter = {p.strip().upper() for p in (pages or ()) if p and p.strip()}
    cls_filter = net_class.strip().lower() if net_class and net_class.strip() else None

    matched_pins: list[PinRecord] = []
    for p in netlist.iter_pins():
        if des_filter and p.designator.upper() not in des_filter:
            continue
        if net_filter and p.net.upper() not in net_filter:
            continue
        if cls_filter and p.net_class.lower() != cls_filter:
            continue
        if page_filter and p.page_title.upper() not in page_filter:
            continue
        matched_pins.append(p)

    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), 2000))
    page_pins = matched_pins[safe_offset : safe_offset + safe_limit]

    # Network metadata stays project-wide. Endpoints and NC flags belong to this slice.
    matched_nets = {p.net for p in matched_pins if p.net}
    endpoints: dict[str, list[str]] = {}
    for p in page_pins:
        if p.net:
            endpoints.setdefault(p.net, []).append(f"{p.designator}.{p.pin_number}")

    result: dict[str, Any] = {
        "project_digest": netlist.project_digest(),
        "query": {
            "designators": sorted(des_filter, key=natural_sort_key),
            "nets": sorted(net_filter, key=natural_sort_key),
            "net_class": cls_filter,
            "pages": sorted(page_filter),
            "offset": safe_offset,
            "limit": safe_limit,
            "format": fmt,
        },
        "page_info": {
            "total_matched_pins": len(matched_pins),
            "returned_pins": len(page_pins),
            "offset": safe_offset,
            "has_more": (safe_offset + len(page_pins)) < len(matched_pins),
            "next_offset": (
                safe_offset + len(page_pins)
                if safe_offset + len(page_pins) < len(matched_pins)
                else None
            ),
            "matched_nets": len(matched_nets),
        },
    }

    if fmt == "csv":
        result["csv"] = netlist.to_csv(pins=page_pins)
    else:
        result["pins"] = [p.to_compact_dict() for p in page_pins]
        result["nets"] = []
        for ng in netlist.nets:
            if ng.net not in endpoints:
                continue
            row = {
                "net": ng.net,
                "net_class": ng.net_class,
                "pin_count": len(ng.pins),
                "endpoints": endpoints[ng.net],
                "omitted": len(ng.pins) - len(endpoints[ng.net]),
            }
            if ng.is_auto_named:
                row["is_auto_named"] = True
            if ng.diff_mate:
                row["diff_mate"] = ng.diff_mate
            result["nets"].append(row)

    if include_unconnected:
        page_keys = {(p.designator, p.pin_number) for p in page_pins}
        result["unconnected_pins"] = [
            u.to_dict()
            for u in netlist.unconnected_pins
            if (u.designator, u.pin_number) in page_keys
        ]

    if netlist.pcb_parity is not None:
        result["pcb_parity"] = netlist.pcb_parity
    if netlist.parse_warnings:
        result["parse_warnings"] = list(netlist.parse_warnings)

    return result


__all__ = [
    "SCHEMA_VERSION",
    "ComponentPinout",
    "NetClass",
    "NetEndpoint",
    "NetGroup",
    "PinRecord",
    "ProjectPinNetlist",
    "UnconnectedPin",
    "UnconnectedReason",
    "build_project_pin_netlist",
    "classify_universal_net",
    "detect_diff_pairs",
    "is_auto_named_net",
    "natural_sort_key",
    "slice_pinout",
]
