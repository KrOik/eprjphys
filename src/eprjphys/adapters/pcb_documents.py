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
    entries: list[dict] = []
    entries_by_uuid: dict[str, dict] = {}
    current: dict | None = None
    if standalone:
        current = {
            "ordinal": 1,
            "title": "",
            "parts": set(),
            "pins": set(),
            "document_uuid": None,
            "board_id": "",
            "untouched_standalone": True,
        }
        entries.append(current)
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
            if doc.get("docType") == "PCB":
                raw_uuid = doc.get("uuid")
                norm_uuid = str(raw_uuid).strip() if raw_uuid is not None else ""
                if norm_uuid and norm_uuid in entries_by_uuid:
                    current = entries_by_uuid[norm_uuid]
                elif (
                    current is not None
                    and current.get("untouched_standalone")
                    and not (
                        current["parts"]
                        or current["pins"]
                        or current["title"]
                        or current["board_id"]
                    )
                ):
                    current["document_uuid"] = raw_uuid
                    current["untouched_standalone"] = False
                    if norm_uuid:
                        entries_by_uuid[norm_uuid] = current
                else:
                    current = {
                        "ordinal": len(entries) + 1,
                        "title": "",
                        "parts": set(),
                        "pins": set(),
                        "document_uuid": raw_uuid,
                        "board_id": "",
                        "untouched_standalone": False,
                    }
                    entries.append(current)
                    if norm_uuid:
                        entries_by_uuid[norm_uuid] = current
            else:
                current = None
            continue
        if current is None or not any(
            k in header_text for k in ('"COMPONENT"', '"PAD_NET"', '"META"')
        ):
            continue
        try:
            header = json.loads(header_text)
        except json.JSONDecodeError:
            continue
        kind = header.get("type")
        if kind == "META":
            tomb, meta = _decode_payload(decoder, raw)
            if not tomb and isinstance(meta, dict):
                current["untouched_standalone"] = False
                new_title = display_field(str(meta.get("title") or "").strip())
                if new_title:
                    current["title"] = new_title
                new_board = str(meta.get("board") or "").strip()
                if new_board:
                    current["board_id"] = new_board
        elif kind in ("COMPONENT", "PAD_NET"):
            current["untouched_standalone"] = False
            bucket = current["parts"] if kind == "COMPONENT" else current["pins"]
            rid = str(header.get("id", ""))
            if raw.strip() in ("", "|"):
                bucket.discard(rid)
            else:
                bucket.add(rid)
    for entry in entries:
        yield PCBSource(
            member,
            entry["ordinal"],
            entry["title"],
            len(entry["parts"]),
            len(entry["pins"]),
            document_uuid=entry["document_uuid"],
            board_id=entry["board_id"],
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
