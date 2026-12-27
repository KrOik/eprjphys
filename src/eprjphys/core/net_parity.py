"""Electrical endpoint identity shared by pinout inspection, ERC and signoff."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_unassigned_net_name

Endpoint = tuple[str, str]
PinAssignment = tuple[str, str, str]


def pcb_terminals(board: BoardGeometry) -> list[PinAssignment]:
    """Collapse only identical pad assignments, e.g. repeated layers of one PTH.

    Library vias and bare mounting drills have no terminal to match. A missing
    footprint, however, must not erase a known PAD_NET assignment. Retain
    contradictory assignments so that a matching row cannot hide a split pin.
    """
    return sorted(
        {
            (pad.refdes, str(pad.pin), "" if is_unassigned_net_name(pad.net) else pad.net)
            for pad in board.pads
            if pad.refdes and pad.is_netlist_pin
        }
    )


class PinNetIndex:
    """Index the *complete* input before taking an intersection of shared pins."""

    def __init__(self, rows: Iterable[PinAssignment]) -> None:
        self.names: dict[Endpoint, str] = {}
        self.groups: dict[str, set[Endpoint]] = defaultdict(set)
        self.counts: Counter[Endpoint] = Counter()
        self.conflicts: dict[Endpoint, set[str]] = {}
        for ref, pin, net in rows:
            key = (ref, pin)
            self.counts[key] += 1
            if net:
                self.groups[net].add(key)
            if not ref or not pin:
                continue
            prev = self.names.setdefault(key, net)
            if prev != net:
                self.conflicts.setdefault(key, {prev}).add(net)

    def proven_renames(
        self,
        pcb: PinNetIndex,
        aliases: Mapping[str, str] | None = None,
        pcb_aliases: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Return verified schematic -> PCB labels, never a fuzzy string match.

        Both sides must have exactly the same set of unique endpoints. This
        also applies to alternative names of an explicit schematic short, so
        the two sides of a split PCB net can never be merged by an alias.
        """
        result = {}
        for name, endpoints in self.groups.items():
            if len(endpoints) < 2 or any(
                not all(k) or self.counts[k] != 1 or pcb.counts[k] != 1 for k in endpoints
            ):
                continue
            pcb_name = pcb.names[next(iter(endpoints))]
            if not pcb_name or name == pcb_name or endpoints != pcb.groups[pcb_name]:
                continue
            if (
                (aliases and aliases.get(pcb_name) == name)
                or (pcb_aliases and pcb_aliases.get(name) == pcb_name)
                or (_automatic(name, endpoints) and _automatic(pcb_name, endpoints))
            ):
                result[name] = pcb_name
        return result


def _automatic(name: str, endpoints: set[Endpoint]) -> bool:
    if re.fullmatch(r"\$\d*[Nn]\d+", name):
        return True
    if not name.startswith(("NET_AUTO_", "$")):
        return False
    anchor = name[1:] if name.startswith("$") else name.removeprefix("NET_AUTO_")
    return any(anchor == f"{ref}_{pin}" for ref, pin in endpoints)
