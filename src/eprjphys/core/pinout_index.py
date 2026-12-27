"""Read-only per-project pin, page, part and net directories."""

from __future__ import annotations

import json
from collections import defaultdict
from copy import copy, deepcopy
from dataclasses import replace
from typing import get_args

from .device_fields import display_field
from .pinout import (
    PIN_CSV_COLUMNS,
    NetClass,
    PinRecord,
    ProjectPinNetlist,
    build_project_pin_netlist,
    natural_sort_key,
    pin_csv_row,
    pin_rows_csv,
    slice_pinout,
)
from .query_index import (
    DEFAULT_PAGE_SIZE,
    PostingIndex,
    compact_titles,
    finish_page,
    search_text,
    table_page,
    validate_page,
)

PIN_VIEWS = ("pages", "parts", "nets", "pins")
PIN_CLASSES = (*get_args(NetClass), "unconnected")


def _normalized(values):
    if values is None:
        return []
    if not isinstance(values, (list, tuple)) or any(
        not isinstance(v, str) or not v.strip() for v in values
    ):
        raise ValueError("Filter values must be non-empty names.")
    return [v.strip().casefold() for v in values]


def _page_directory(netlist, page_pins):
    """Avoid a second normalization when no endpoint occurs on more than one page."""
    seen = {}
    for pin in page_pins:
        key = (pin.designator.strip(), pin.pin_number.strip())
        page = pin.page_title.strip()
        if seen.setdefault(key, page) != page:
            return build_project_pin_netlist(
                page_pins,
                project_name=netlist.project_name,
                source_kind=netlist.source_kind,
                pages=netlist.pages,
                separate_pages=True,
            )
    return netlist


class PinoutIndex:
    """Search project data without expanding common networks or emitting whole pages."""

    def __init__(self, netlist: ProjectPinNetlist, *, page_pins: list[PinRecord] | None = None):
        self.netlist = netlist
        directory = _page_directory(netlist, page_pins or [])
        self.per_page = directory is not netlist
        self.pins = directory.iter_pins()
        self.pcb_nets: dict[tuple[str, str], str] | None = None
        self.keys = PostingIndex(len(self.pins))
        self.text = []
        self._groups = {}
        self.parts = {
            c.designator: (
                display_field(c.value, c.device.get("value"), c.device.get("model"), c.symbol),
                display_field(c.footprint, c.device.get("package")),
            )
            for c in netlist.components
        }
        self.nets = {n.net: n for n in directory.nets}
        self.shared_parts = {c.designator for c in directory.components if len(c.pages) > 1}
        for pos, p in enumerate(self.pins):
            self.keys.add("designators", p.designator.casefold(), pos)
            self.keys.add("nets", p.net.casefold(), pos)
            self.keys.add("net_class", p.net_class.casefold(), pos)
            self.keys.add("pages", p.page_title.casefold(), pos)
            self.text.append(
                " ".join(
                    (
                        f"{p.designator}.{p.pin_number}",
                        p.pin_name,
                        p.net,
                        p.page_title,
                        *self._part_fields(p),
                    )
                ).casefold()
            )
        self.digest = {
            k: v
            for k, v in directory.project_digest().items()
            if k not in {"content_hash", "pinout_ref", "pages"}
        }
        if self.per_page:
            self.digest.update(pin_scope="per_page", canonical_pins=netlist.total_pins())
        self.digest["warning_count"] = len(netlist.parse_warnings)
        if parity := netlist.pcb_parity:
            self.digest["pcb_parity"] = self._parity_summary(parity)

    def _parity_summary(self, parity):
        summary = {
            "net_mismatch_count": parity.get("net_mismatch_count", 0),
            "auto_rename_pin_count": parity.get("auto_rename_pin_count", 0),
            "auto_rename_net_count": parity.get("auto_rename_net_count", 0),
            "alias_pin_count": parity.get("alias_pin_count", 0),
            "alias_net_count": parity.get("alias_net_count", 0),
            "review_pin_count": parity.get("review_pin_count", 0),
            "schematic_only_count": len(parity.get("schematic_only_components", ())),
            "pcb_only_count": len(parity.get("pcb_only_components", ())),
        }
        if self.per_page:
            summary["scope"] = "canonical"
        return summary

    def with_parity(self, parity, *, pcb_nets):
        """Share the immutable records and postings without modifying either response."""
        view = copy(self)
        view.pcb_nets = pcb_nets
        view.netlist = replace(self.netlist, pcb_parity=parity)
        view.digest = dict(self.digest, pcb_parity=self._parity_summary(parity))
        return view

    def _part_fields(self, pin):
        if pin.designator in self.shared_parts:
            return display_field(pin.value, pin.symbol), display_field(pin.footprint)
        return self.parts[pin.designator]

    def _part_row(self, name, pins):
        fields = self.parts[name]
        if name in self.shared_parts:
            # A repeated designator can identify different parts in different sheets.
            # Omit ambiguous fields until the caller narrows the scope.
            alternatives = {self._part_fields(p) for p in pins}
            fields = next(iter(alternatives)) if len(alternatives) == 1 else ("", "")
        return [
            name,
            *fields,
            len(pins),
            len({p.net for p in pins if p.net}),
            len({p.page_title for p in pins if p.page_title}),
        ]

    def _unconnected_reason(self, pin):
        if not pin.net:
            return "nc_mark" if pin.no_connect else "no_net"
        return "single_pin_net" if len(self.nets[pin.net].pins) == 1 else ""

    def _group_positions(self, view, positions, filtered):
        if not filtered and view in self._groups:
            return self._groups[view]
        groups = defaultdict(list)
        if view == "pages" and not filtered:
            groups.update({page: [] for page in self.netlist.pages})
        for i in positions:
            p = self.pins[i]
            if view == "nets":
                if p.net:
                    groups[p.net].append(p)
            elif view == "pages":
                if p.page_title:
                    groups[p.page_title].append(p)
            else:
                groups[p.designator].append(p)
        result = sorted(groups, key=natural_sort_key), groups
        # At most one directory for each unfiltered view. Never cache arbitrary free text.
        if not filtered:
            self._groups[view] = result
        return result

    def query(
        self,
        *,
        view=None,
        columns=None,
        designators=None,
        nets=None,
        net_class=None,
        pages=None,
        search=None,
        offset=0,
        limit=DEFAULT_PAGE_SIZE,
        include_unconnected=True,
        fmt="compact_json",
        full=False,
    ) -> dict:
        validate_page(offset, limit)
        if view is not None and view not in PIN_VIEWS:
            raise ValueError(f"view must be one of {PIN_VIEWS}.")
        if fmt == "csv" and view not in (None, "pins"):
            raise ValueError("CSV is available for the pins view.")
        needle = search_text(search)
        filters = dict(
            designators=_normalized(designators),
            nets=_normalized(nets),
            pages=_normalized(pages),
            net_class=_normalized([net_class] if net_class else None),
        )
        filtered = any(filters.values()) or bool(needle)
        # Keep the established object format for tiny projects and explicit audit calls.
        tiny = len(self.pins) <= DEFAULT_PAGE_SIZE and fmt != "csv"
        legacy = not self.per_page or (full and not pages)
        if columns is None and not view and not needle and legacy and (full or tiny):
            out = slice_pinout(
                self.netlist,
                designators=designators,
                nets=nets,
                net_class=net_class,
                pages=pages,
                offset=offset,
                limit=limit,
                fmt=fmt,
                include_unconnected=include_unconnected,
            )
            if not full:
                out["project_digest"] = deepcopy(self.digest)
                compact_titles(out)
                out.pop("pcb_parity", None)
                out.pop("parse_warnings", None)
            elif "pcb_parity" in out:
                out["pcb_parity"] = deepcopy(out["pcb_parity"])
            if full or len(json.dumps(out, ensure_ascii=False).encode()) <= 4096 - 128:
                return out
            view = "pins"

        positions = self.keys.select(**filters)
        if needle:
            positions = [i for i in positions if needle in self.text[i]]
        if not view:
            if filtered or fmt == "csv":
                view = "pins"
            else:
                view = "pages" if len(self.netlist.pages) > 1 else "parts"
        paging = dict(offset=offset, limit=limit, full=full, projection=columns)
        if fmt == "csv":

            def csv_row(i):
                row = pin_csv_row(self.pins[positions[i]])
                if not full:
                    row[6:8] = [display_field(v) for v in row[6:8]]
                return row

            table = table_page("pins", PIN_CSV_COLUMNS, len(positions), csv_row, **paging)
        elif view == "pins":

            def pin_row(i):
                p = self.pins[positions[i]]
                row = [
                    p.designator,
                    p.pin_number,
                    p.pin_name,
                    p.net,
                    p.net_class,
                    p.page_title,
                    p.electrical_type,
                ]
                if include_unconnected:
                    row.append(self._unconnected_reason(p))
                if self.pcb_nets is not None:
                    row.append(self.pcb_nets.get((p.designator, p.pin_number)))
                return row

            net_column = "sheet_net" if self.pcb_nets is not None else "net"
            cols = f"designator pin pin_name {net_column} net_class page electrical_type"
            if include_unconnected:
                cols += " unconnected_reason"
            if self.pcb_nets is not None:
                cols += " pcb_net"
            table = table_page(view, cols, len(positions), pin_row, **paging)
            if self.pcb_nets is not None:
                if nets or net_class:
                    table["net_filter_scope"] = "sheet_net"
                page_pins = (
                    self.pins[i] for i in positions[offset : offset + table["page"]["returned"]]
                )
                if any(self.pcb_nets.get((p.designator, p.pin_number)) != p.net for p in page_pins):
                    table["pcb_note"] = (
                        "Use pcb_net for PCB measurements. Confirm with eprjphys_board_inspect "
                        "view=pads. Null means no unique conductive land."
                    )
        else:
            keys, groups = self._group_positions(view, positions, filtered)

            def group_row(i):
                k = keys[i]
                pins = groups[k]
                if view == "parts":
                    return self._part_row(k, pins)
                n_parts = len({p.designator for p in pins})
                if view == "pages":
                    return [k, n_parts, len(pins), len({p.net for p in pins if p.net})]
                net = self.nets[k]
                return [k, net.net_class, len(pins), n_parts, len(net.pins), net.diff_mate]

            cols = {
                "parts": "designator value footprint pins nets pages",
                "pages": "page parts pins nets",
                "nets": "net net_class pins parts project_pins diff_mate",
            }
            table = table_page(view, cols[view], len(keys), group_row, **paging)
        return finish_page(
            {"project_digest": deepcopy(self.digest), **table},
            full=full,
            csv_writer=pin_rows_csv if fmt == "csv" else None,
        )
