"""Streaming ingestion of JLC EDA Pro board records.

The latest payload of each PCB record is kept as raw bytes and decoded only when the board is
assembled. On large boards that is several times smaller than holding every decoded object.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Any

from eprjphys.adapters.format_errors import BoardFormatError, describe_error
from eprjphys.adapters.jlc_records import (
    RecordReader,
    decode_payload,
    record_place,
)
from eprjphys.core.ir import Model3DBinding

_PCB_RECORD_TYPES: frozenset[str] = frozenset(
    {
        "LAYER",
        "LAYER_PHYS",
        "LAYER_FILL",
        "NET",
        "NET_CLASS",
        "NETCLASS",
        "RULE",
        "LINE",
        "ARC",
        "VIA",
        "PAD",
        "PAD_NET",
        "COMPONENT",
        "ATTR",
        "POUR",
        "POURED",
        "FILL",
        "TEARDROP",
        "REGION",
        "POLY",
        "STRING",
        "META",
        "PREFERENCE",
    }
)
_PCB_GEOMETRY_RECORD_TYPES: frozenset[str] = frozenset(
    {
        "LINE",
        "ARC",
        "VIA",
        "PAD",
        "PAD_NET",
        "COMPONENT",
        "POUR",
        "POURED",
        "FILL",
        "LAYER_FILL",
        "REGION",
        "POLY",
    }
)
_FOOTPRINT_GRAPHIC_TYPES = frozenset({"LINE", "ARC", "POLY", "FILL"})
_FOOTPRINT_RECORD_TYPES = _FOOTPRINT_GRAPHIC_TYPES | {"PAD", "VIA", "CANVAS", "META"}
_DEVICE_BINDING_KEYS = ("3D Model", "3D Model Title", "3D Model Transform", "Footprint")


def contains_pcb(stream: Iterable[bytes]) -> bool:
    """Skip schematic-only project streams before ingesting any of their record IDs."""
    reader = RecordReader(stream)
    reader.skip_document = True
    for line_no, _, _, raw in reader:
        _, doc = decode_payload(raw, place=record_place("", line_no, "DOCHEAD"))
        if isinstance(doc, dict) and doc.get("docType") == "PCB":
            return True
    return False


_contains_pcb = contains_pcb


def _device_name_uuid(attrs: dict[str, Any]) -> str:
    """Return the DEVICE uuid carried by a COMPONENT `DeviceName` JSON attribute."""
    parsed: Any = attrs.get("DeviceName")
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except json.JSONDecodeError:
            return ""
    if isinstance(parsed, dict) and isinstance(parsed.get("uuid"), str):
        return parsed["uuid"].strip()
    return ""


class PcbDocumentSelector:
    """Follow DOCHEAD records so that one geometry never mixes several independent PCBs."""

    def __init__(self, requested: int | None) -> None:
        self.automatic = requested is None
        self.selected = 1 if requested is None else requested
        self._count = 0
        self._by_uuid: dict[str, int] = {}

    def open(self, uuid: str) -> tuple[int, bool]:
        """Return `(ordinal, is_extra)` of the PCB document that starts here."""
        if uuid and uuid in self._by_uuid:
            return self._by_uuid[uuid], False
        self._count += 1
        if uuid:
            self._by_uuid[uuid] = self._count
        return self._count, self.automatic and self._count > 1


_PcbDocumentSelector = PcbDocumentSelector


class _RawRecords:
    """Latest raw payload per record key, decoded once by whoever needs it."""

    __slots__ = ("_items",)

    def __init__(self) -> None:
        self._items: dict[Any, tuple[str, int, str, str, bytes]] = {}

    def __bool__(self) -> bool:
        return bool(self._items)

    def __iter__(self) -> Iterator[Any]:
        """Inspect live identifiers without decoding or consuming record bodies."""
        return iter(self._items)

    def store(
        self, key: Any, member: str, line_no: int, rec_type: str, rid: str, raw: bytes
    ) -> None:
        if raw.lstrip()[:1] == b"{":
            # A replaced record keeps its original position, as in the editor.
            self._items[key] = (member, line_no, rec_type, rid, raw)
            return
        # Decode the rare other shapes now: only an object replaces the stored record.
        tombstone, _ = decode_payload(raw, place=record_place(member, line_no, rec_type, rid))
        if tombstone:
            self._items.pop(key, None)

    def clear(self) -> None:
        self._items.clear()

    def take(self) -> Iterator[tuple[Any, dict[str, Any], tuple[str, int, str, str]]]:
        """Yield live `(key, payload, place_args)` in file order, releasing each one."""
        items = self._items
        for key in list(items):
            *where, raw = items.pop(key)
            try:
                payload = decode_payload(raw)[1]
            except BoardFormatError:
                # Decode again only to name the damaged record.
                payload = decode_payload(raw, place=record_place(*where))[1]
            yield key, payload, tuple(where)


class _ParsedBoardState:
    """Mutable accumulator for streaming JLC EDA `.epcb2` / `.epru` ingestion."""

    def __init__(self) -> None:
        self.seen_pcb_dochead = False
        self.valid_pcb_records = 0
        self.skipped_pcb_docs = 0
        self.selected_pcb_ordinal = 1
        self.records: dict[str, _RawRecords] = {t: _RawRecords() for t in _PCB_RECORD_TYPES}
        # Footprint UUID -> records keyed by (type, id); META and CANVAS exist once.
        self.footprints: dict[str, _RawRecords] = {}
        self.device_3d: dict[str, Model3DBinding] = {}
        self.fp_3d: dict[str, Model3DBinding] = {}
        self._device_attrs: dict[str, dict[str, str]] = {}

    def _restart_pcb(self) -> None:
        for bucket in self.records.values():
            bucket.clear()
        self.valid_pcb_records = 0

    # -- Device library ------------------------------------------------------

    def _record_device_3d(self, dev_uuid: str, attrs: dict[str, Any]) -> None:
        if not dev_uuid:
            return
        bucket = self._device_attrs.setdefault(dev_uuid, {})
        for key in _DEVICE_BINDING_KEYS:
            val = attrs.get(key)
            if val is not None and str(val).strip():
                bucket[key] = str(val).strip()
        model_uuid = bucket.get("3D Model", "")
        if model_uuid:
            binding = Model3DBinding(
                uuid=model_uuid,
                title=bucket.get("3D Model Title", ""),
                transform=bucket.get("3D Model Transform", ""),
            )
            self.device_3d[dev_uuid] = binding
            fp_uid = bucket.get("Footprint", "")
            if fp_uid:
                self.fp_3d[fp_uid] = binding

    def ingest_project_json(self, raw_bytes: bytes) -> None:
        """Extract device 3D model bindings from a `.eprj3` / `.epro2` `project.json`."""
        try:
            data = json.loads(raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError(f"Corrupt project.json: {describe_error(exc)}") from exc
        if not isinstance(data, dict):
            raise ValueError("Corrupt project.json: expected a JSON object.")
        devices = data.get("devices")
        if not isinstance(devices, dict):
            return
        for dev_uuid, entry in devices.items():
            if isinstance(entry, dict):
                attrs = entry.get("attributes")
                self._record_device_3d(
                    str(dev_uuid), attrs if isinstance(attrs, dict) else entry
                )

    def resolve_3d_binding(
        self, merged_attrs: dict[str, str], fp_uid: str
    ) -> Model3DBinding | None:
        direct_uuid = str(merged_attrs.get("3D Model") or "").strip()
        if direct_uuid:
            return Model3DBinding(
                uuid=direct_uuid,
                title=str(merged_attrs.get("3D Model Title") or "").strip(),
                transform=str(merged_attrs.get("3D Model Transform") or "").strip(),
            )
        dev_uid = (
            str(merged_attrs.get("Device") or merged_attrs.get("deviceUuid") or "").strip()
            or _device_name_uuid(merged_attrs)
        )
        if dev_uid and dev_uid in self.device_3d:
            return self.device_3d[dev_uid]
        if fp_uid and fp_uid in self.fp_3d:
            return self.fp_3d[fp_uid]
        return None

    # -- Record streams ------------------------------------------------------

    def ingest_stream(
        self,
        stream: Iterable[bytes],
        *,
        default_doc_type: str | None,
        default_fp_uuid: str | None = None,
        pcb_ordinal: int | None = None,
        member: str = "",
    ) -> None:
        """Read one member; `member` names the file in error messages."""
        doc_type = None if pcb_ordinal and pcb_ordinal > 1 else default_doc_type
        doc_uuid = default_fp_uuid or ""
        pcbs = _PcbDocumentSelector(pcb_ordinal)
        self.selected_pcb_ordinal = pcbs.selected

        def is_unused() -> bool:
            if doc_type == "PCB":
                return False
            return doc_type not in ("FOOTPRINT", "DEVICE") or not doc_uuid

        reader = RecordReader(stream, member=member, strict=True)
        reader.skip_document = is_unused()
        for line_no, rec_type, rec_id, raw in reader:
            if rec_type == "DOCHEAD":
                # Always inspect DOCHEAD to switch sub-document context.
                place = record_place(member, line_no, "DOCHEAD")
                _, payload = decode_payload(raw, place=place)
                if not isinstance(payload, dict):
                    raise ValueError(f"Invalid DOCHEAD payload on {place}: expected a JSON object.")
                doc_type = str(payload.get("docType") or "")
                doc_uuid = str(payload.get("uuid") or "")
                if doc_type == "PCB" and not self._open_pcb(pcbs, doc_uuid.strip()):
                    doc_type = None
                reader.skip_document = is_unused()
            elif doc_type == "PCB":
                if rec_type in _PCB_RECORD_TYPES:
                    rid = str(rec_id)
                    self.records[rec_type].store(rid, member, line_no, rec_type, rid, raw)
                    self.valid_pcb_records += 1
            elif doc_type == "FOOTPRINT":
                if rec_type in _FOOTPRINT_RECORD_TYPES:
                    rid = str(rec_id)
                    single = rec_type in ("META", "CANVAS")
                    if rid or single:
                        self.footprints.setdefault(doc_uuid, _RawRecords()).store(
                            (rec_type, "" if single else rid), member, line_no, rec_type, rid, raw
                        )
            elif rec_type in ("META", "ATTR"):
                _, payload = decode_payload(
                    raw, place=record_place(member, line_no, rec_type, rec_id)
                )
                if isinstance(payload, dict):
                    self._ingest_device_record(doc_uuid, rec_type, payload)

    def _open_pcb(self, pcbs: _PcbDocumentSelector, uuid: str) -> bool:
        ordinal, is_extra = pcbs.open(uuid)
        if is_extra:
            self.skipped_pcb_docs += 1
            if not any(self.records[t] for t in _PCB_GEOMETRY_RECORD_TYPES):
                self._restart_pcb()
                pcbs.selected = self.selected_pcb_ordinal = ordinal
        if ordinal != pcbs.selected:
            return False
        self.seen_pcb_dochead = True
        return True

    def _ingest_device_record(self, uuid: str, rec_type: str, payload: dict[str, Any]) -> None:
        if rec_type == "META":
            attrs = payload.get("attributes")
            if isinstance(attrs, dict):
                self._record_device_3d(uuid, attrs)
            self._record_device_3d(uuid, payload)
            return
        key = str(payload.get("key") or "")
        value = payload.get("value")
        if key and value is not None:
            self._record_device_3d(uuid, {key: value})
