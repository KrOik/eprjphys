"""Discover PCB documents without combining record IDs or coordinates across boards."""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path

from eprjphys.core.device_fields import display_field

from .jlc_eprj3 import (
    _check_zip_archive_metadata,
    _decode_payload,
    _is_jlc_zip_file,
    _iter_guarded_zip_lines,
    _iter_record_lines,
    _validate_zip_member,
    _ZipByteBudget,
    load_jlc_board,
)
from .kicad_pcb import load_kicad_board


@dataclass(frozen=True, slots=True)
class PCBSource:
    """Internal selector. Ordinals are local to a member, never global project IDs."""

    member: str | None
    ordinal: int
    title: str
    components: int | None
    pad_nets: int | None
    kicad: bool = False
    document_uuid: str | None = None
    board_id: str = ""


def _scan(stream, member, *, standalone):
    decoder = json.JSONDecoder()
    parts, pins = set(), set()
    count = 0
    title = ""
    document_uuid = None
    board_id = ""
    active = standalone
    for header_text, raw in _iter_record_lines(stream):
        if '"DOCHEAD"' in header_text:
            try:
                header = json.loads(header_text)
            except json.JSONDecodeError:
                continue
            if header.get("type") != "DOCHEAD":
                continue
            tomb, doc = _decode_payload(decoder, raw)
            if tomb or not isinstance(doc, dict):
                continue
            if active and count:
                yield PCBSource(
                    member,
                    count,
                    title,
                    len(parts),
                    len(pins),
                    document_uuid=document_uuid,
                    board_id=board_id,
                )
            active = doc.get("docType") == "PCB"
            if active:
                document_uuid = doc.get("uuid")
                count += 1
                title = ""
                board_id = ""
                parts.clear()
                pins.clear()
            continue
        if not active or not any(k in header_text for k in ('"COMPONENT"', '"PAD_NET"', '"META"')):
            continue
        try:
            header = json.loads(header_text)
        except json.JSONDecodeError:
            continue
        kind = header.get("type")
        if kind == "META":
            tomb, meta = _decode_payload(decoder, raw)
            if not tomb and isinstance(meta, dict):
                title = display_field(str(meta.get("title") or "").strip())
                board_id = str(meta.get("board") or "")
        elif kind in ("COMPONENT", "PAD_NET"):
            bucket = parts if kind == "COMPONENT" else pins
            rid = str(header.get("id", ""))
            if raw.strip() in ("", "|"):
                bucket.discard(rid)
            else:
                bucket.add(rid)
    if active:
        yield PCBSource(
            member,
            count or 1,
            title,
            len(parts),
            len(pins),
            document_uuid=document_uuid,
            board_id=board_id,
        )


def _discover(path: Path):
    if path.is_dir():
        members = sorted(path.rglob("*.epcb2")) or sorted(path.rglob("*.epru"))
        if not members:
            for member in sorted(path.glob("*.kicad_pcb")):
                yield PCBSource(member.name, 1, member.stem, None, None, kicad=True)
        for member in members:
            with member.open("rb") as stream:
                yield from _scan(
                    stream,
                    member.relative_to(path).as_posix(),
                    standalone=member.suffix.lower() == ".epcb2",
                )
        return
    suffix = path.suffix.lower()
    if suffix == ".eprj3" and not _is_jlc_zip_file(path):
        yield from _discover(path.parent)
        return
    if suffix in {".epro2", ".zip"} or (suffix == ".eprj3" and _is_jlc_zip_file(path)):
        from eprjphys.core.vault_crypto import board_zip_source

        with zipfile.ZipFile(board_zip_source(path)) as zf:
            infos = zf.infolist()
            for item in infos:
                _validate_zip_member(item.filename)
            budget = _ZipByteBudget()
            for ext in (".epru", ".epcb2"):
                members = [item for item in infos if item.filename.lower().endswith(ext)]
                _check_zip_archive_metadata(members)
                found = False
                for item in sorted(members, key=lambda z: z.filename):
                    for doc in _scan(
                        _iter_guarded_zip_lines(zf, item, budget),
                        item.filename,
                        standalone=ext == ".epcb2",
                    ):
                        found = True
                        yield doc
                if found:
                    break
    elif suffix in {".epru", ".epcb2"}:
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(path) as stream:
            yield from _scan(stream, None, standalone=suffix == ".epcb2")
    elif suffix in {".kicad_pro", ".kicad_pcb"}:
        yield PCBSource(None, 1, path.stem, None, None, kicad=True)


def pcb_documents(path: Path) -> tuple[PCBSource, ...]:
    return tuple(_discover(path))


def load_document(path: Path, source: PCBSource):
    """Select the PCB and shared footprint library. Never join unrelated sheet designators."""
    if source.kicad:
        return load_kicad_board(path / source.member if source.member else path)
    return load_jlc_board(path, pcb_member=source.member, pcb_ordinal=source.ordinal)
