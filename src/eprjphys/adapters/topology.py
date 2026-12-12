"""Shared project loading for the CLI, bridge and MCP topology surfaces."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.topology import BoardTopology, extract_board_topology


def topology_sources(path: Path) -> tuple[ProjectPinNetlist, BoardGeometry | None]:
    board = None
    if path.suffix.lower() not in {".json", ".esch2", ".esch"}:
        try:
            board = load_board(path)
        except (ValueError, FileNotFoundError):
            # An exported project may contain only schematic pages.
            pinout = extract_project_pinout(path, include_pcb_parity=False)
            if not pinout.components:
                raise
            return pinout, None
    return extract_project_pinout(path, include_pcb_parity=False, board=board), board


def uploaded_sources(raw: bytes, filename: str) -> tuple[ProjectPinNetlist, BoardGeometry | None]:
    with TemporaryDirectory(prefix="eprjphys_topology_") as folder:
        path = Path(folder) / Path(filename).name
        path.write_bytes(raw)
        return topology_sources(path)


def merge_device_attributes(
    live: ProjectPinNetlist | None, archive: ProjectPinNetlist
) -> ProjectPinNetlist:
    """Fill sparse primitive data only for matching devices. Host properties take priority."""
    if live is None:
        return archive
    devices = {c.designator: c.device for c in archive.components if c.device}
    merged = []
    for c in live.components:
        info = devices.get(c.designator, {})
        if any(
            c.device.get(k) and info.get(k) and c.device[k] != info[k]
            for k in ("model", "supplier_part")
        ):
            info = {}
        merged.append(replace(c, device={**info, **c.device}))
    return replace(live, components=tuple(merged))


def load_project_topology(path: Path) -> BoardTopology:
    return extract_board_topology(*topology_sources(path))
