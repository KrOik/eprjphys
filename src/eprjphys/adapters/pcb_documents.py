"""Discover PCB documents without combining record IDs or coordinates across boards."""

from __future__ import annotations

from pathlib import Path

from .jlc_eprj3 import (
    PCBSource,
    _discover_jlc_pcb_documents,
    load_jlc_board,
)
from .jlc_eprj3 import (
    _scan_jlc_pcb_stream as _scan,
)
from .kicad_pcb import load_kicad_board


def _discover(path: Path):
    if path.is_dir():
        found_jlc = False
        for doc in _discover_jlc_pcb_documents(path):
            found_jlc = True
            yield doc
        if not found_jlc:
            for member in sorted(path.glob("*.kicad_pcb")):
                yield PCBSource(member.name, 1, member.stem, None, None, kicad=True)
        return
    if path.suffix.lower() in {".kicad_pro", ".kicad_pcb"}:
        yield PCBSource(None, 1, path.stem, None, None, kicad=True)
        return
    yield from _discover_jlc_pcb_documents(path)


def pcb_documents(path: Path) -> tuple[PCBSource, ...]:
    return tuple(_discover(path))


def load_document(path: Path, source: PCBSource):
    """Select the PCB and shared footprint library. Never join unrelated sheet designators."""
    if source.kicad:
        return load_kicad_board(path / source.member if source.member else path)
    return load_jlc_board(path, pcb_member=source.member, pcb_ordinal=source.ordinal)


__all__ = ["PCBSource", "_scan", "load_document", "pcb_documents"]
