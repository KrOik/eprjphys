"""Shared project loading for the CLI, bridge and MCP topology surfaces."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import _is_jlc_zip_file
from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.adapters.pcb_documents import PCBSource, load_document, pcb_documents
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.topology import DEFAULT_DECAP_PROXIMITY_MM, BoardTopology, extract_board_topology

_JLC_CONTAINER_SUFFIXES: frozenset[str] = frozenset({".epro2", ".eprj3", ".zip", ".epru", ".epcb2"})
_SCHEMATIC_ONLY_SUFFIXES: frozenset[str] = frozenset({".json", ".esch2", ".esch"})


def _enrich_board_from_pinout(board: BoardGeometry, pinout: ProjectPinNetlist) -> None:
    """Enrich PCB components from an already-parsed schematic pinout without re-reading disk."""
    if not board.components or pinout.source_kind != "jlc_epro2_schematic":
        return
    devices: dict[str, dict[str, str]] = {}
    names: dict[str, dict[str, str]] = {}
    types: dict[str, dict[str, str]] = {}
    for comp in pinout.components:
        if comp.device:
            devices[comp.designator] = dict(comp.device)
        for pin in comp.pins:
            if pin.no_connect:
                continue
            if pin.pin_name:
                names.setdefault(comp.designator, {})[pin.pin_number] = pin.pin_name
            if pin.electrical_type != "unspecified":
                types.setdefault(comp.designator, {})[pin.pin_number] = pin.electrical_type
    if not (devices or names or types):
        return
    board.components = [
        replace(
            part,
            attributes=devices.get(part.refdes, {}) | part.attributes,
            pin_functions=names.get(part.refdes, {}) | part.pin_functions,
            pin_types=types.get(part.refdes, {}) | part.pin_types,
            value=part.value or devices.get(part.refdes, {}).get("value", ""),
        )
        for part in board.components
    ]


def draft_project_intent(board: BoardGeometry, path: Path | None = None) -> PowerIntent:
    """Use the power tree only when its terminals exist on this exact copper net."""
    pins = None
    if path and path.suffix.lower() in {".epro2", ".eprj3"}:
        # Geometry remains usable when the optional schematic cannot be read.
        with suppress(ValueError, KeyError, OSError, BadZipFile):
            pins = extract_project_pinout(path, board=board, include_pcb_parity=False)
    return draft_power_intent_from_board(board, pinout=pins)


def complete_rail_roles(intent: PowerIntent, draft: PowerIntent) -> PowerIntent:
    """Fill gaps without replacing declared roles or mutating the stored intent."""
    rails = []
    for rail in intent.rails:
        inferred = draft.get_rail(rail.net)
        if not inferred or rail.confirmed or (rail.source_refs and rail.load_refs):
            rails.append(rail)
            continue
        sources = rail.source_refs or inferred.source_refs
        specified = {k.split(".", 1)[0] for k in (*rail.sink_currents, *rail.sink_weights)}
        loads = rail.load_refs or sorted(specified) or inferred.load_refs
        rails.append(
            replace(
                rail,
                source_refs=sources,
                load_refs=[r for r in loads if r not in sources],
                role_source=inferred.role_source,
                optional_load_refs=[r for r in inferred.optional_load_refs if r not in loads],
            )
        )
    return replace(intent, rails=rails)


def primary_pcb(documents: tuple[PCBSource, ...]) -> PCBSource:
    """Choose one populated layout deterministically when no active PCB is supplied."""
    return max(documents, key=lambda d: (d.components or 0, d.pad_nets or 0))


def topology_sources(
    path: Path, *, document_uuid: str | None = None, cached_board: BoardGeometry | None = None
) -> tuple[ProjectPinNetlist, BoardGeometry | None]:
    if path.is_file() and path.suffix.lower() == ".eprj3" and not _is_jlc_zip_file(path):
        path = path.parent
    board = cached_board
    suffix = path.suffix.lower()
    if path.is_dir() or suffix in _JLC_CONTAINER_SUFFIXES:
        documents = pcb_documents(path)
        if len(documents) > 1 and not documents[0].kicad:
            selected = next(
                (d for d in documents if document_uuid and d.document_uuid == document_uuid), None
            )
            if document_uuid and selected is None:
                raise ValueError("当前 PCB 与工程中的板卡不匹配，请重新同步后解析拓扑。")
            doc = selected or primary_pcb(documents)
            board = load_document(path, doc)
            # Never pass empty string "" as schematic_board: extract_project_pinout treats
            # non-None "" as an explicit board_id filter and drops all schematic sheets.
            schematic_board = (doc.board_id or "").strip() or None
            pins = extract_project_pinout(
                path, board=board, include_pcb_parity=False, schematic_board=schematic_board
            )
            _enrich_board_from_pinout(board, pins)
            mode = "当前" if selected else "按器件数自动选择"
            note = f"工程包含 {len(documents)} 张 PCB，{mode} {doc.title or board.name}。"
            return replace(pins, parse_warnings=(*pins.parse_warnings, note)), board
        if len(documents) == 1 and not documents[0].kicad and board is None:
            # Load the PCB directly and parse the schematic once instead of letting
            # `load_board` + `extract_project_pinout` parse the schematic archive twice.
            board = load_document(path, documents[0])
            pins = extract_project_pinout(path, include_pcb_parity=False, board=board)
            _enrich_board_from_pinout(board, pins)
            return pins, board
        if not documents and board is None:
            # Schematic-only container: avoid a doomed `load_board` archive scan first.
            pinout = extract_project_pinout(path, include_pcb_parity=False)
            if pinout.components:
                return pinout, None
    if board is None and suffix not in _SCHEMATIC_ONLY_SUFFIXES:
        try:
            board = load_board(path)
        except (ValueError, FileNotFoundError):
            # An exported project may contain only schematic pages.
            pinout = extract_project_pinout(path, include_pcb_parity=False)
            if not pinout.components:
                raise
            return pinout, None
    return extract_project_pinout(path, include_pcb_parity=False, board=board), board


def uploaded_sources(
    raw: bytes,
    filename: str,
    *,
    document_uuid: str | None = None,
    cached_board: BoardGeometry | None = None,
) -> tuple[ProjectPinNetlist, BoardGeometry | None]:
    with TemporaryDirectory(prefix="eprjphys_topology_") as folder:
        path = Path(folder) / Path(filename).name
        path.write_bytes(raw)
        return topology_sources(path, document_uuid=document_uuid, cached_board=cached_board)


def merge_device_attributes(
    live: ProjectPinNetlist | None, archive: ProjectPinNetlist
) -> ProjectPinNetlist:
    """Fill sparse primitive data only for matching devices. Host properties take priority."""
    if live is None:
        return archive
    devices = {c.designator: c for c in archive.components}
    merged = []
    for c in live.components:
        saved = devices.get(c.designator)
        info = saved.device if saved else {}
        if any(
            c.device.get(k) and info.get(k) and c.device[k] != info[k]
            for k in ("model", "supplier_part")
        ):
            merged.append(c)
            continue
        # Match the complete pin map before borrowing missing host metadata.
        pins = c.pins
        if saved and {(p.pin_number, p.net) for p in pins} == {
            (p.pin_number, p.net) for p in saved.pins
        }:
            prior = {p.pin_number: p for p in saved.pins}
            pins = tuple(
                replace(
                    p,
                    pin_name=prior[p.pin_number].pin_name
                    if p.pin_name in ("", p.pin_number)
                    else p.pin_name,
                    electrical_type=prior[p.pin_number].electrical_type
                    if p.electrical_type in ("", "unspecified")
                    else p.electrical_type,
                )
                for p in pins
            )
        merged.append(
            replace(c, pins=pins, device={**info, **{k: v for k, v in c.device.items() if v}})
        )
    return replace(
        live,
        components=tuple(merged),
        parse_warnings=tuple(dict.fromkeys((*live.parse_warnings, *archive.parse_warnings))),
    )


def load_project_topology(
    path: Path, *, decap_proximity_mm: float = DEFAULT_DECAP_PROXIMITY_MM
) -> BoardTopology:
    return extract_board_topology(*topology_sources(path), decap_proximity_mm=decap_proximity_mm)
