"""Offline V3/V4 JLC EDA Pro (`.eprj3` / `.epro2` / `.epcb2` / `.esch2`) format auditor.

Calibrated against real JLC EDA Pro V4 client saves (aligned with `validate.js` 1.12+):
- Identifies `DOCHEAD` by parsed header `head.get("type") == "DOCHEAD"` (supports V4 heads
  with `ticket`, bare V3 heads without `ticket`, 16/32-char hex UUIDs, and legacy path-style
  `profile.owner.uuid`).
- Flags zero-byte or `DOCHEAD`-less documents, corrupt JSON after `||` (never swallowing
  corrupt payloads as `{}`), and `COMPONENT` / `WIRE` records missing `id`.
- Enforces per-document `(ticket, id)` pair uniqueness while allowing shared `ticket` across
  distinct `id` values and out-of-order `ticket` sequences.
- Validates `.eprj3` / `.ecfg` / `.evar` / `.esch2` `SCH_PAGE` UUID mappings, embedded
  `DEVICE` / `SYMBOL` / `FOOTPRINT` references, `PAD_NET <-> NET <-> COMPONENT` linkage,
  and `ATTR.parentId` (explicitly allowing cross-document element IDs and `NO_CONNECT`
  instance paths `eNNNN(-i)eNN...`).
"""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.adapters.jlc_eprj3 import (
    _check_zip_archive_metadata,
    _iter_guarded_zip_lines,
    _parse_keyed_id,
    _validate_zip_member,
    _ZipByteBudget,
)
from eprjphys.core.payload import (
    compact_value,
    normalize_path_str,
    sanitize_error_text,
    truncate_top_n,
)

# Extensions parsed as JLC EDA Pro record streams (`{header}||{body}|`).
_RECORD_STREAM_SUFFIXES: frozenset[str] = frozenset(
    {
        ".epcb2",
        ".esch2",
        ".esym2",
        ".efoo2",
        ".edev2",
        ".epru",
        ".ecfg",
        ".evar",
        ".eprj3",
    }
)
_ZIP_CONTAINER_SUFFIXES: frozenset[str] = frozenset({".epro2", ".zip"})

# Instance-path ids (`NO_CONNECT` pins, footprint metadata): element-id chains such as
# `e21050-e31`, `e55-ie307` or `e100-ie20-ie3` (aligned with `validate.js`). The compact
# `e12e34` / `e12ie34` forms are also accepted.
_NO_CONNECT_INSTANCE_PATH_RE = re.compile(r"^e\d+(?:-?i?e\d+)+$")
# `<component head id>-<pin path>`: the client writes NO_CONNECT this way when the owner
# head id is a random hex atom; it is valid when the owner id exists.
_OWNER_PIN_PATH_TAIL_RE = re.compile(r"^i?e\d+(?:-i?e\d+)*$")
_HEX16_OR_32_RE = re.compile(r"^(?:[0-9a-fA-F]{16}|[0-9a-fA-F]{32})$")

# Valid UUID shapes: 16/32-char hex (with optional hyphens) or legacy path-style owner UUIDs.
_HEX_UUID_RE = re.compile(
    r"^(?:[0-9a-fA-F]{16}|[0-9a-fA-F]{32}|"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
# Legacy/local owner ids are directory paths (`org/user`, `D:\\Documents\\LCEDA-Pro\\projects`).
_PATH_STYLE_UUID_RE = re.compile(r"^(?:[A-Za-z]:)?[\\/]?[^\\/]+(?:[\\/][^\\/]+)+[\\/]?$")

_REQUIRED_ID_RECORD_TYPES: frozenset[str] = frozenset({"COMPONENT", "WIRE"})
_EMBEDDED_DOC_TYPES: frozenset[str] = frozenset({"DEVICE", "SYMBOL", "FOOTPRINT"})
# Copper records whose `netName` must be declared by a NET record (`validate.js`).
_NET_BEARING_RECORD_TYPES: frozenset[str] = frozenset({"VIA", "POUR", "FILL"})


@dataclass(frozen=True, slots=True)
class FormatAuditFinding:
    """Single structured diagnostic from offline JLC format auditing."""

    severity: str  # "error", "warning", "info"
    code: str
    message: str
    file_rel: str | None = None
    line_no: int | None = None
    record_type: str | None = None
    record_id: str | None = None
    hint: str | None = None


def _finding_sort_key(item: FormatAuditFinding) -> tuple[int, str, str, int, str, str]:
    sev_rank = {"error": 0, "warning": 1, "warn": 1, "info": 2}
    return (
        sev_rank.get(item.severity.lower(), 9),
        item.code,
        item.file_rel or "",
        item.line_no if item.line_no is not None else 10**9,
        item.record_id or "",
        item.message,
    )


@dataclass(slots=True)
class FormatAuditResult:
    """Aggregated offline V3/V4 format audit report."""

    ok: bool
    path: Path
    format_version: str | None = None
    files_checked: int = 0
    documents_checked: int = 0
    error_count: int = 0
    warning_count: int = 0
    info_count: int = 0
    findings: list[FormatAuditFinding] = field(default_factory=list)

    def to_compact_dict(
        self,
        *,
        top_n: int = 20,
        base: Path | None = None,
    ) -> dict[str, Any]:
        """Return a bounded, canonical dict projection for CLI/MCP/signoff responses."""
        kept, omitted = truncate_top_n(
            self.findings,
            top_n,
            sort_key=_finding_sort_key,
        )
        raw: dict[str, Any] = {
            "ok": self.ok,
            "path": normalize_path_str(self.path, base=base),
            "format_version": self.format_version,
            "files_checked": self.files_checked,
            "documents_checked": self.documents_checked,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
            "findings": [
                compact_value(
                    {
                        "severity": f.severity,
                        "code": f.code,
                        "message": sanitize_error_text(f.message, base=base),
                        "file": f.file_rel,
                        "line": f.line_no,
                        "record_type": f.record_type,
                        "record_id": f.record_id,
                        "hint": f.hint,
                    },
                    path_base=base,
                )
                for f in kept
            ],
        }
        if omitted > 0:
            raw["findings_omitted"] = omitted
        return compact_value(
            raw,
            omit_defaults={"error_count": 0, "warning_count": 0, "info_count": 0},
            keep_keys=frozenset({"ok", "path", "files_checked", "documents_checked"}),
            path_base=base,
        )


def is_no_connect_instance_path(parent_id: str) -> bool:
    """Return True if `parent_id` matches a `NO_CONNECT` instance path (`eNNNN(-i)eNN...`)."""
    return bool(_NO_CONNECT_INSTANCE_PATH_RE.match(parent_id))


def is_valid_dochead_uuid(value: Any, *, allow_path_style: bool = False) -> bool:
    """Check whether a DOCHEAD/owner UUID has a recognized non-empty format."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    if _HEX_UUID_RE.match(cleaned):
        return True
    if allow_path_style and _PATH_STYLE_UUID_RE.match(cleaned):
        return True
    # Allow simple identifier slugs used by synthetic/minimal project fixtures (e.g. "pcb_mini4").
    return bool(re.match(r"^[A-Za-z0-9_.-]{2,128}$", cleaned))


def _is_owner_pin_path(parent_id: str, owner_ids: set[str]) -> bool:
    """Return True for `<owner head id>-<pin path>` ids whose owner exists in the document."""
    cut = parent_id.find("-")
    if cut <= 0:
        return False
    return parent_id[:cut] in owner_ids and bool(
        _OWNER_PIN_PATH_TAIL_RE.match(parent_id[cut + 1 :])
    )


def _device_name_uuid(attrs: Any) -> str | None:
    """Return the DEVICE uuid from a COMPONENT `attrs.DeviceName` JSON string, if any."""
    if not isinstance(attrs, dict):
        return None
    raw = attrs.get("DeviceName")
    parsed: Any = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if isinstance(parsed, dict):
        uid = parsed.get("uuid")
        if isinstance(uid, str) and uid.strip():
            return uid.strip()
    return None


def _is_tombstone_body(body_raw: str) -> bool:
    """Return True when the payload after `||` represents a deletion tombstone."""
    stripped = body_raw.strip()
    return stripped == "" or stripped == "|"


def _parse_body_json(body_raw: str) -> tuple[bool, Any, str | None]:
    """Strictly parse JSON payload after `||`.

    Returns `(is_tombstone, parsed_value, error_message)`.
    Never silently coerces corrupt JSON into `{}`.
    """
    if _is_tombstone_body(body_raw):
        return True, None, None
    cleaned = body_raw.rstrip()
    if cleaned.endswith("|"):
        cleaned = cleaned[:-1]
    cleaned = cleaned.strip()
    if not cleaned:
        return True, None, None
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return False, None, f"Corrupt JSON payload after '||': {exc.msg} (pos {exc.pos})"
    return False, value, None


@dataclass(slots=True)
class _DocumentContext:
    file_rel: str
    doc_type: str
    doc_uuid: str
    has_ticket_head: bool
    title: str = ""
    live_ids: set[str] = field(default_factory=set)
    seen_ticket_id_pairs: set[tuple[Any, str]] = field(default_factory=set)
    nets: set[str] = field(default_factory=set)
    saw_net_record: bool = False
    components: set[str] = field(default_factory=set)
    pad_nets: dict[str, tuple[int, str | None, str | None]] = field(default_factory=dict)
    attrs: dict[str, tuple[int, str | None, str | None, Any]] = field(default_factory=dict)
    net_uses: list[tuple[int, str, str, str]] = field(default_factory=list)
    invalid_vias: dict[str, int] = field(default_factory=dict)
    component_refs: dict[str, tuple[int, dict[str, str]]] = field(default_factory=dict)
    device_refs: dict[str, tuple[int, dict[str, str]]] = field(default_factory=dict)


@dataclass(slots=True)
class _AuditCollector:
    path: Path
    is_container: bool
    findings: list[FormatAuditFinding] = field(default_factory=list)
    files_checked: int = 0
    documents: list[_DocumentContext] = field(default_factory=list)
    seen_v4: bool = False
    seen_v3: bool = False

    # Cross-document registries
    all_live_ids: set[str] = field(default_factory=set)
    all_doc_uuids: set[str] = field(default_factory=set)
    doc_uuids_by_type: dict[str, set[str]] = field(default_factory=dict)
    embedded_uuids: dict[str, set[str]] = field(
        default_factory=lambda: {"DEVICE": set(), "SYMBOL": set(), "FOOTPRINT": set()}
    )
    declared_sch_pages: list[tuple[str, int | None, str]] = field(default_factory=list)
    declared_pcb_uuids: list[tuple[str, int | None, str]] = field(default_factory=list)
    declared_sch_docs: list[tuple[str, int | None, str]] = field(default_factory=list)
    esch2_page_uuids: set[str] = field(default_factory=set)
    epcb2_uuids: set[str] = field(default_factory=set)

    def add(
        self,
        severity: str,
        code: str,
        message: str,
        *,
        file_rel: str | None = None,
        line_no: int | None = None,
        record_type: str | None = None,
        record_id: str | None = None,
        hint: str | None = None,
    ) -> None:
        self.findings.append(
            FormatAuditFinding(
                severity=severity,
                code=code,
                message=message,
                file_rel=file_rel,
                line_no=line_no,
                record_type=record_type,
                record_id=record_id,
                hint=hint,
            )
        )


def _extract_string_field(body: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _collect_section_uuids(section: Any, keys: tuple[str, ...]) -> list[str]:
    """Return uuids from a dict-of-entries or list-of-entries index section."""
    out: list[str] = []
    if isinstance(section, dict):
        for entry_key, entry_val in section.items():
            if isinstance(entry_val, dict):
                uid = _extract_string_field(entry_val, keys) or str(entry_key).strip()
            else:
                uid = str(entry_key).strip()
            if uid:
                out.append(uid)
    elif isinstance(section, list):
        for item in section:
            if isinstance(item, dict):
                uid = _extract_string_field(item, (*keys, "id"))
                if uid:
                    out.append(uid)
            elif isinstance(item, str) and item.strip():
                out.append(item.strip())
    return out


def _collect_project_index_refs(
    data: Any,
    file_rel: str,
    line_no: int | None,
    collector: _AuditCollector,
) -> None:
    """Extract SCH / SCH_PAGE / PCB UUID references from `.eprj3` / `.ecfg` / `.evar` payloads.

    Real V4 folder indexes keep the maps under `profile` (`profile.schematics` = SCH docs in
    `.ecfg`, `profile.sheets` = SCH_PAGE docs in `.esch2`, `profile.pcbs` = PCB docs).
    Legacy `project.json` files keep `schematics.{uuid}.sheets[]` at top level.
    `boards` are board groupings, not documents, and are never treated as PCB uuids.
    """
    if not isinstance(data, dict):
        return
    profile = data.get("profile")
    scopes: list[tuple[dict[str, Any], bool]] = [(data, False)]
    if isinstance(profile, dict):
        scopes.append((profile, True))

    for scope, is_profile in scopes:
        schematics = scope.get("schematics")
        if isinstance(schematics, dict):
            for entry_key, entry_val in schematics.items():
                if not isinstance(entry_val, dict):
                    continue
                sheets = entry_val.get("sheets") or entry_val.get("pages")
                if isinstance(sheets, list):
                    for suid in _collect_section_uuids(sheets, ("uuid", "pageUuid")):
                        collector.declared_sch_pages.append((file_rel, line_no, suid))
                elif is_profile:
                    sch_uuid = _extract_string_field(entry_val, ("uuid",)) or str(entry_key)
                    sch_uuid = sch_uuid.strip()
                    if sch_uuid:
                        collector.declared_sch_docs.append((file_rel, line_no, sch_uuid))
        elif isinstance(schematics, list):
            for item in schematics:
                if isinstance(item, dict):
                    sheets = item.get("sheets") or item.get("pages")
                    for suid in _collect_section_uuids(sheets, ("uuid", "pageUuid")):
                        collector.declared_sch_pages.append((file_rel, line_no, suid))

        for key in ("sheets", "pages", "schPages", "SCH_PAGE"):
            for suid in _collect_section_uuids(scope.get(key), ("uuid", "pageUuid")):
                collector.declared_sch_pages.append((file_rel, line_no, suid))

        for puid in _collect_section_uuids(scope.get("pcbs"), ("uuid", "pcbUuid")):
            collector.declared_pcb_uuids.append((file_rel, line_no, puid))

    if isinstance(profile, dict):
        owner = profile.get("owner")
        owner_uuid = owner.get("uuid") if isinstance(owner, dict) else None
        if isinstance(owner_uuid, str) and owner_uuid.strip():
            if not _HEX16_OR_32_RE.match(owner_uuid.strip()):
                collector.add(
                    "warning",
                    "NON_HEX_OWNER_UUID",
                    "profile.owner.uuid is not a hex uuid (path/legacy form; the client "
                    "accepts it).",
                    file_rel=file_rel,
                    line_no=line_no,
                )
        else:
            collector.add(
                "error",
                "MISSING_OWNER_UUID",
                "profile.owner.uuid must be a uuid or path string.",
                file_rel=file_rel,
                line_no=line_no,
            )


def _audit_json_index_file(
    raw_bytes: bytes,
    file_rel: str,
    collector: _AuditCollector,
) -> None:
    """Validate a pure JSON project file (`project.json`, JSON `.eprj3`, `.ecfg`, `.evar`)."""
    collector.files_checked += 1
    if not raw_bytes or not raw_bytes.strip():
        collector.add(
            "error",
            "EMPTY_DOCUMENT",
            f"Zero-byte or empty project file: {file_rel}",
            file_rel=file_rel,
            line_no=1,
        )
        return
    try:
        data = json.loads(raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        collector.add(
            "error",
            "CORRUPT_INDEX_JSON",
            f"Corrupt JSON in {file_rel}: {exc.msg} (line {exc.lineno})",
            file_rel=file_rel,
            line_no=exc.lineno,
        )
        return
    if isinstance(data, dict):
        _collect_project_index_refs(data, file_rel, 1, collector)


_SIMPLE_RECORD_HEADER = re.compile(
    r'\{"type":"([A-Z0-9_]+)","id":"([a-zA-Z0-9_-]+)","ticket":(0|[1-9][0-9]{0,15})\}'
)


def _audit_record_stream(
    lines: Iterable[bytes],
    file_rel: str,
    collector: _AuditCollector,
) -> None:
    """Audit a single JLC EDA Pro record-stream file (`{header}||{body}|`)."""
    collector.files_checked += 1
    suffix = Path(file_rel).suffix.lower()

    # Register embedded library filename stems (e.g. FOOTPRINT/fp_ic.efoo2 -> fp_ic).
    stem = Path(file_rel).stem
    norm_rel = file_rel.replace("\\", "/").upper()
    if suffix == ".efoo2" or "/FOOTPRINT/" in f"/{norm_rel}":
        collector.embedded_uuids["FOOTPRINT"].add(stem)
    elif suffix == ".esym2" or "/SYMBOL/" in f"/{norm_rel}":
        collector.embedded_uuids["SYMBOL"].add(stem)
    elif suffix == ".edev2" or "/DEVICE/" in f"/{norm_rel}":
        collector.embedded_uuids["DEVICE"].add(stem)

    current_doc: _DocumentContext | None = None
    non_empty_lines = 0
    saw_dochead = False

    doc_uuids_in_file: set[str] = set()

    for line_no, raw_line in enumerate(lines, start=1):
        text = raw_line.decode("utf-8", errors="replace").strip()
        if line_no == 1:
            text = text.lstrip("\ufeff")
        if not text:
            continue
        non_empty_lines += 1

        # Some `.eprj3`/`.ecfg`/`.evar` files are plain JSON objects rather than record streams.
        if (
            non_empty_lines == 1
            and "||" not in text
            and text.startswith("{")
            and suffix in {".eprj3", ".ecfg", ".evar"}
        ):
            remaining = [text] + [
                r.decode("utf-8", errors="replace")
                for r in lines  # consume rest of stream
            ]
            full_text = "\n".join(remaining)
            try:
                data = json.loads(full_text)
            except json.JSONDecodeError as exc:
                collector.add(
                    "error",
                    "CORRUPT_INDEX_JSON",
                    f"Corrupt JSON in {file_rel}: {exc.msg} (line {exc.lineno})",
                    file_rel=file_rel,
                    line_no=exc.lineno,
                )
                return
            if isinstance(data, dict):
                _collect_project_index_refs(data, file_rel, 1, collector)
            return

        if "||" not in text:
            collector.add(
                "error",
                "INVALID_RECORD_SYNTAX",
                f"Line {line_no} is missing '||' record delimiter.",
                file_rel=file_rel,
                line_no=line_no,
            )
            continue

        h_str, body_raw = text.split("||", 1)
        try:
            match = _SIMPLE_RECORD_HEADER.fullmatch(h_str)
            head = (
                {"type": match[1], "id": match[2], "ticket": int(match[3])}
                if match
                else json.loads(h_str)
            )
        except json.JSONDecodeError as exc:
            collector.add(
                "error",
                "INVALID_HEADER_JSON",
                f"Invalid header JSON on line {line_no}: {exc.msg}",
                file_rel=file_rel,
                line_no=line_no,
            )
            continue

        if not isinstance(head, dict):
            collector.add(
                "error",
                "INVALID_HEADER_JSON",
                f"Record header on line {line_no} must be a JSON object.",
                file_rel=file_rel,
                line_no=line_no,
            )
            continue

        rec_type = head.get("type")
        rec_type_str = str(rec_type) if isinstance(rec_type, str) else ""
        rec_id_raw = head.get("id")
        rec_id_str = (
            rec_id_raw
            if isinstance(rec_id_raw, str)
            else (json.dumps(rec_id_raw, separators=(",", ":")) if rec_id_raw is not None else None)
        )
        ticket = head.get("ticket")

        is_tombstone, body, body_err = _parse_body_json(body_raw)
        if body_err is not None:
            collector.add(
                "error",
                "CORRUPT_BODY_JSON",
                body_err,
                file_rel=file_rel,
                line_no=line_no,
                record_type=rec_type_str or None,
                record_id=rec_id_str,
            )
            continue

        # DOCHEAD identification strictly via parsed `head.get("type") == "DOCHEAD"`.
        if head.get("type") == "DOCHEAD":
            saw_dochead = True
            has_ticket = "ticket" in head and head.get("ticket") is not None
            if has_ticket:
                collector.seen_v4 = True
            else:
                collector.seen_v3 = True

            if is_tombstone or not isinstance(body, dict):
                collector.add(
                    "error",
                    "INVALID_DOCHEAD_BODY",
                    "DOCHEAD record must have a JSON object body.",
                    file_rel=file_rel,
                    line_no=line_no,
                    record_type="DOCHEAD",
                )
                continue

            doc_type = str(body.get("docType") or "").strip().upper()
            doc_uuid = str(body.get("uuid") or "").strip()
            if not doc_uuid:
                collector.add(
                    "error",
                    "MISSING_DOCHEAD_UUID",
                    f"DOCHEAD in {file_rel} is missing 'uuid'.",
                    file_rel=file_rel,
                    line_no=line_no,
                    record_type="DOCHEAD",
                )
            elif not is_valid_dochead_uuid(doc_uuid):
                collector.add(
                    "warning",
                    "UNUSUAL_DOCHEAD_UUID",
                    f"DOCHEAD uuid {doc_uuid!r} does not match standard 16/32-hex format.",
                    file_rel=file_rel,
                    line_no=line_no,
                    record_type="DOCHEAD",
                )

            # Validate optional `profile.owner.uuid` (allows legacy path-style owner UUIDs).
            profile = body.get("profile")
            if isinstance(profile, dict):
                owner = profile.get("owner")
                if (
                    isinstance(owner, dict)
                    and owner.get("uuid") is not None
                    and not is_valid_dochead_uuid(owner.get("uuid"), allow_path_style=True)
                ):
                    collector.add(
                        "warning",
                        "INVALID_OWNER_UUID",
                        f"DOCHEAD profile.owner.uuid {owner.get('uuid')!r} is malformed.",
                        file_rel=file_rel,
                        line_no=line_no,
                        record_type="DOCHEAD",
                    )

            current_doc = _DocumentContext(
                file_rel=file_rel,
                doc_type=doc_type,
                doc_uuid=doc_uuid,
                has_ticket_head=has_ticket,
            )
            collector.documents.append(current_doc)
            if doc_uuid:
                if doc_uuid in doc_uuids_in_file:
                    collector.add(
                        "error",
                        "DUPLICATE_DOC_UUID",
                        f"Document uuid {doc_uuid!r} appears more than once in {file_rel}.",
                        file_rel=file_rel,
                        line_no=line_no,
                        record_type="DOCHEAD",
                        record_id=doc_uuid,
                    )
                doc_uuids_in_file.add(doc_uuid)
                collector.all_doc_uuids.add(doc_uuid)
                collector.doc_uuids_by_type.setdefault(doc_type, set()).add(doc_uuid)
                if doc_type in _EMBEDDED_DOC_TYPES:
                    collector.embedded_uuids[doc_type].add(doc_uuid)
                if doc_type == "SCH_PAGE" or (
                    suffix == ".esch2" and doc_type not in _EMBEDDED_DOC_TYPES
                ):
                    collector.esch2_page_uuids.add(doc_uuid)
                if doc_type == "PCB" or suffix == ".epcb2":
                    collector.epcb2_uuids.add(doc_uuid)
            continue

        if current_doc is None:
            collector.add(
                "error",
                "RECORD_BEFORE_DOCHEAD",
                f"Record '{rec_type_str or 'UNKNOWN'}' appeared before any DOCHEAD.",
                file_rel=file_rel,
                line_no=line_no,
                record_type=rec_type_str or None,
                record_id=rec_id_str,
            )
            # Create a fallback context so downstream checks can still proceed on remaining lines.
            current_doc = _DocumentContext(
                file_rel=file_rel,
                doc_type="",
                doc_uuid="",
                has_ticket_head=False,
            )
            collector.documents.append(current_doc)

        # Missing `id` on COMPONENT / WIRE records.
        if rec_type_str in _REQUIRED_ID_RECORD_TYPES and not rec_id_str:
            collector.add(
                "error",
                "MISSING_RECORD_ID",
                f"{rec_type_str} record on line {line_no} is missing required 'id'.",
                file_rel=file_rel,
                line_no=line_no,
                record_type=rec_type_str,
            )

        # Per-document `(ticket, id)` pair uniqueness (shared tickets for distinct ids and
        # out-of-order tickets are explicitly permitted).
        if (
            isinstance(ticket, (int, float))
            and not isinstance(ticket, bool)
            and rec_id_str is not None
        ):
            pair = (ticket, rec_id_str)
            if pair in current_doc.seen_ticket_id_pairs:
                collector.add(
                    "error",
                    "DUPLICATE_TICKET_ID",
                    f"Duplicate (ticket={ticket!r}, id={rec_id_str!r}) pair in document.",
                    file_rel=file_rel,
                    line_no=line_no,
                    record_type=rec_type_str or None,
                    record_id=rec_id_str,
                )
            else:
                current_doc.seen_ticket_id_pairs.add(pair)

        # Maintain live record ID sets (tombstones remove the ID from live state).
        if rec_id_str is not None:
            if is_tombstone:
                current_doc.live_ids.discard(rec_id_str)
            else:
                current_doc.live_ids.add(rec_id_str)

        # Record-type-specific tracking for semantic & cross-reference validation.
        if rec_type_str == "VIA" and current_doc.doc_type == "PCB" and rec_id_str:
            # TPcbVia.viaType uses NORMAL for through vias. Validate only the final
            # live value. Older partial records can omit the field.
            if is_tombstone:
                current_doc.invalid_vias.pop(rec_id_str, None)
            elif isinstance(body, dict) and "viaType" in body:
                if body["viaType"] not in ("NORMAL", "BLIND", "SUTURE"):
                    current_doc.invalid_vias[rec_id_str] = line_no
                else:
                    current_doc.invalid_vias.pop(rec_id_str, None)

        if rec_type_str == "SCH_PAGE":
            if not is_tombstone and isinstance(body, dict):
                page_uuid = _extract_string_field(body, ("uuid", "pageUuid"))
                if not page_uuid and rec_id_str:
                    keyed = _parse_keyed_id(rec_id_str)
                    if len(keyed) >= 2 and isinstance(keyed[1], str):
                        page_uuid = keyed[1]
                    elif isinstance(rec_id_str, str) and not rec_id_str.startswith("["):
                        page_uuid = rec_id_str
                if page_uuid:
                    if current_doc.doc_type in {"PROJECT", "CONFIG", "VARIANT"} or suffix in {
                        ".eprj3",
                        ".ecfg",
                        ".evar",
                    }:
                        collector.declared_sch_pages.append((file_rel, line_no, page_uuid))
                    else:
                        collector.esch2_page_uuids.add(page_uuid)
            continue

        if rec_type_str in _EMBEDDED_DOC_TYPES and not is_tombstone:
            emb_uuid = (
                _extract_string_field(body, ("uuid", "id")) if isinstance(body, dict) else None
            )
            if not emb_uuid and rec_id_str:
                keyed = _parse_keyed_id(rec_id_str)
                emb_uuid = str(keyed[1]) if len(keyed) >= 2 else rec_id_str
            if emb_uuid:
                collector.embedded_uuids[rec_type_str].add(emb_uuid)
            if rec_type_str == "DEVICE" and isinstance(body, dict) and rec_id_str:
                refs: dict[str, str] = {}
                sym_ref = _extract_string_field(body, ("symbol", "symbolUuid"))
                fp_ref = _extract_string_field(body, ("footprint", "footprintUuid"))
                if sym_ref:
                    refs["SYMBOL"] = sym_ref
                if fp_ref:
                    refs["FOOTPRINT"] = fp_ref
                if refs:
                    current_doc.device_refs[rec_id_str] = (line_no, refs)
            continue

        if rec_type_str == "NET":
            current_doc.saw_net_record = True
            keyed = _parse_keyed_id(rec_id_raw)
            net_name: str | None = None
            if len(keyed) >= 2 and isinstance(keyed[1], str):
                net_name = keyed[1]
            elif isinstance(body, dict):
                net_name = _extract_string_field(body, ("name", "netName"))
            if net_name:
                if is_tombstone:
                    current_doc.nets.discard(net_name)
                else:
                    current_doc.nets.add(net_name)
            continue

        if rec_type_str == "COMPONENT":
            if rec_id_str:
                if is_tombstone:
                    current_doc.components.discard(rec_id_str)
                    current_doc.component_refs.pop(rec_id_str, None)
                else:
                    current_doc.components.add(rec_id_str)
                    if isinstance(body, dict):
                        refs = {}
                        dev_ref = _extract_string_field(body, ("device", "deviceUuid"))
                        sym_ref = _extract_string_field(body, ("symbol", "symbolUuid"))
                        fp_ref = _extract_string_field(body, ("footprint", "footprintUuid"))
                        if dev_ref:
                            refs["DEVICE"] = dev_ref
                        if sym_ref:
                            refs["SYMBOL"] = sym_ref
                        if fp_ref:
                            refs["FOOTPRINT"] = fp_ref
                        dn_uuid = _device_name_uuid(body.get("attrs"))
                        if dn_uuid and "DEVICE" not in refs:
                            refs["DEVICE"] = dn_uuid
                        if refs:
                            current_doc.component_refs[rec_id_str] = (line_no, refs)
            continue

        if rec_type_str == "PAD_NET" and rec_id_str:
            if is_tombstone:
                current_doc.pad_nets.pop(rec_id_str, None)
            elif isinstance(body, dict):
                keyed = _parse_keyed_id(rec_id_raw)
                comp_id: str | None = None
                if len(keyed) >= 2 and isinstance(keyed[1], str):
                    comp_id = keyed[1]
                else:
                    comp_id = _extract_string_field(body, ("componentId", "parentId"))
                pad_net = _extract_string_field(body, ("padNet", "netName", "net"))
                current_doc.pad_nets[rec_id_str] = (line_no, comp_id, pad_net)
            continue

        if rec_type_str == "META":
            if is_tombstone:
                current_doc.title = ""
            elif isinstance(body, dict) and "title" in body:
                current_doc.title = str(body.get("title") or "").strip()

        if rec_type_str == "ATTR" and rec_id_str:
            if is_tombstone:
                current_doc.attrs.pop(rec_id_str, None)
            elif isinstance(body, dict):
                parent_id = body.get("parentId")
                parent_str = str(parent_id) if parent_id is not None else None
                key_val = body.get("key")
                key_str = str(key_val) if key_val is not None else None
                current_doc.attrs[rec_id_str] = (line_no, parent_str, key_str, body.get("value"))
            continue

        if (
            rec_type_str in _NET_BEARING_RECORD_TYPES
            and not is_tombstone
            and isinstance(body, dict)
        ):
            used_net = body.get("netName")
            if isinstance(used_net, str) and used_net:
                current_doc.net_uses.append((line_no, rec_type_str, rec_id_str or "", used_net))
            continue

        # Also check index-like records inside `.eprj3` / `.ecfg` / `.evar` record streams.
        if not is_tombstone and isinstance(body, dict) and suffix in {".eprj3", ".ecfg", ".evar"}:
            _collect_project_index_refs(body, file_rel, line_no, collector)

    if non_empty_lines == 0:
        collector.add(
            "error",
            "EMPTY_DOCUMENT",
            f"Zero-byte or whitespace-only document: {file_rel}",
            file_rel=file_rel,
            line_no=1,
        )
    elif not saw_dochead:
        collector.add(
            "error",
            "MISSING_DOCHEAD",
            f"Document {file_rel} does not contain a DOCHEAD record.",
            file_rel=file_rel,
            line_no=1,
        )


def _validate_cross_document_links(collector: _AuditCollector) -> None:
    """Run second-pass cross-document, PAD_NET, ATTR.parentId, and embedded ref checks."""
    # Build global live-ID set across all documents for cross-doc ATTR.parentId support.
    footprint_titles = set()
    for doc in collector.documents:
        collector.all_live_ids.update(doc.live_ids)
        for via_id, line in doc.invalid_vias.items():
            collector.add(
                "error",
                "INVALID_VIA_TYPE",
                "Unknown PCB viaType. Expected NORMAL, BLIND or SUTURE.",
                file_rel=doc.file_rel,
                line_no=line,
                record_type="VIA",
                record_id=via_id,
                hint="Verify the actual layer span. Ordinary through vias use NORMAL.",
            )
        if doc.doc_type == "FOOTPRINT" and doc.doc_uuid and doc.title:
            footprint_titles.add(doc.title)

    # 1. `.eprj3` / `.ecfg` / `.evar` -> `.esch2` SCH_PAGE UUID mapping.
    for file_rel, line_no, page_uuid in collector.declared_sch_pages:
        if page_uuid not in collector.esch2_page_uuids and page_uuid not in collector.all_doc_uuids:
            collector.add(
                "error",
                "MISSING_SCH_PAGE_UUID",
                f"Project index references SCH_PAGE uuid {page_uuid!r}, "
                "which is missing from .esch2 documents.",
                file_rel=file_rel,
                line_no=line_no,
                record_type="SCH_PAGE",
                record_id=page_uuid,
            )

    for file_rel, line_no, sch_uuid in collector.declared_sch_docs:
        if sch_uuid not in collector.all_doc_uuids:
            collector.add(
                "error",
                "MISSING_SCH_UUID",
                f"Project index references schematic uuid {sch_uuid!r}, "
                "which has no SCH document (.ecfg).",
                file_rel=file_rel,
                line_no=line_no,
                record_type="SCH",
                record_id=sch_uuid,
            )

    for file_rel, line_no, pcb_uuid in collector.declared_pcb_uuids:
        if pcb_uuid not in collector.epcb2_uuids and pcb_uuid not in collector.all_doc_uuids:
            collector.add(
                "error",
                "MISSING_PCB_UUID",
                f"Project index references PCB uuid {pcb_uuid!r}, "
                "which is missing from .epcb2 documents.",
                file_rel=file_rel,
                line_no=line_no,
                record_type="PCB",
                record_id=pcb_uuid,
            )

    # 2. Per-document PAD_NET, ATTR.parentId, and embedded DEVICE/SYMBOL/FOOTPRINT refs.
    has_any_embedded = any(bool(s) for s in collector.embedded_uuids.values())
    ref_severity = "error" if (collector.is_container or has_any_embedded) else "warning"

    for doc in collector.documents:
        # 2a. PAD_NET <-> NET <-> COMPONENT
        for pad_net_id, (line_no, comp_id, net_name) in doc.pad_nets.items():
            if not comp_id or comp_id not in doc.components:
                collector.add(
                    "error",
                    "PAD_NET_ORPHAN_COMPONENT",
                    f"PAD_NET {pad_net_id} references unknown component {comp_id!r}.",
                    file_rel=doc.file_rel,
                    line_no=line_no,
                    record_type="PAD_NET",
                    record_id=pad_net_id,
                )
            if net_name and net_name not in doc.nets:
                collector.add(
                    "error" if doc.saw_net_record else "warning",
                    "PAD_NET_UNKNOWN_NET",
                    f"PAD_NET {pad_net_id} references undeclared net {net_name!r}.",
                    file_rel=doc.file_rel,
                    line_no=line_no,
                    record_type="PAD_NET",
                    record_id=pad_net_id,
                )

        for line_no, rec_type, rec_id, net_name in doc.net_uses:
            if net_name not in doc.nets:
                collector.add(
                    "error" if doc.saw_net_record else "warning",
                    "NET_UNDECLARED",
                    f"{rec_type} {rec_id or '?'} uses net {net_name!r} without a NET record.",
                    file_rel=doc.file_rel,
                    line_no=line_no,
                    record_type=rec_type,
                    record_id=rec_id or None,
                )

        # 2b. ATTR.parentId (allows current-doc IDs, cross-doc IDs, doc UUIDs, and NO_CONNECT paths)
        for attr_id, (line_no, parent_id, key_str, val) in doc.attrs.items():
            if parent_id is not None and parent_id != "":
                valid_parent = (
                    parent_id in doc.live_ids
                    or parent_id in collector.all_live_ids
                    or parent_id in collector.all_doc_uuids
                    or is_no_connect_instance_path(parent_id)
                    or _is_owner_pin_path(parent_id, doc.live_ids)
                )
                if not valid_parent:
                    collector.add(
                        "error",
                        "INVALID_ATTR_PARENT",
                        f"ATTR {attr_id} references missing parentId {parent_id!r}.",
                        file_rel=doc.file_rel,
                        line_no=line_no,
                        record_type="ATTR",
                        record_id=attr_id,
                    )

            # Check embedded library references carried via ATTR (Footprint / Symbol / Device).
            if (
                key_str in {"Footprint", "Symbol", "Device"}
                and isinstance(val, str)
                and val.strip()
            ):
                ref_kind = key_str.upper()
                ref_uuid = val.strip()
                # A library document may label itself with META.title (even when
                # META follows ATTR). A component's actual reference still needs an ID.
                if (
                    not parent_id
                    and ref_kind in {"SYMBOL", "FOOTPRINT"}
                    and doc.doc_type == ref_kind
                    and ref_uuid == doc.title
                ):
                    continue
                # A part-prefixed footprint title can retain the original package
                # label (e.g. IC123_QFN28_4X4 / QFN28_4X4). Never infer an alias
                # for instances, other documents, or UUIDs with a local suffix.
                if (
                    not parent_id
                    and doc.doc_type == ref_kind == "FOOTPRINT"
                    and doc.title.endswith("_" + ref_uuid)
                    and not _HEX_UUID_RE.fullmatch(ref_uuid.partition("_")[0])
                ):
                    continue
                # SYMBOL library templates can also declare their default footprint
                # by name. Accept only an embedded footprint title, never an arbitrary
                # label, PCB component reference, or device UUID.
                if (
                    not parent_id
                    and doc.doc_type == "SYMBOL"
                    and ref_kind == "FOOTPRINT"
                    and ref_uuid in footprint_titles
                ):
                    continue
                known_set = collector.embedded_uuids.get(ref_kind, set())
                if (
                    ref_uuid not in known_set
                    and ref_uuid not in collector.all_doc_uuids
                    and (known_set or collector.is_container)
                ):
                    collector.add(
                        ref_severity,
                        f"MISSING_{ref_kind}_REF",
                        f"ATTR {attr_id} ({key_str}) references missing embedded "
                        f"{ref_kind} {ref_uuid!r}.",
                        file_rel=doc.file_rel,
                        line_no=line_no,
                        record_type="ATTR",
                        record_id=attr_id,
                    )

        # 2c. Embedded refs on COMPONENT & DEVICE bodies
        for comp_id, (line_no, refs) in doc.component_refs.items():
            for ref_kind, ref_uuid in refs.items():
                known_set = collector.embedded_uuids.get(ref_kind, set())
                if ref_uuid not in known_set and ref_uuid not in collector.all_doc_uuids:
                    collector.add(
                        ref_severity,
                        f"MISSING_{ref_kind}_REF",
                        f"COMPONENT {comp_id} references missing embedded {ref_kind} {ref_uuid!r}.",
                        file_rel=doc.file_rel,
                        line_no=line_no,
                        record_type="COMPONENT",
                        record_id=comp_id,
                    )

        for dev_id, (line_no, refs) in doc.device_refs.items():
            for ref_kind, ref_uuid in refs.items():
                known_set = collector.embedded_uuids.get(ref_kind, set())
                if ref_uuid not in known_set and ref_uuid not in collector.all_doc_uuids:
                    collector.add(
                        ref_severity,
                        f"MISSING_{ref_kind}_REF",
                        f"DEVICE {dev_id} references missing embedded {ref_kind} {ref_uuid!r}.",
                        file_rel=doc.file_rel,
                        line_no=line_no,
                        record_type="DEVICE",
                        record_id=dev_id,
                    )


def _iter_file_lines(file_path: Path) -> Iterator[bytes]:
    with file_path.open("rb") as fh:
        yield from fh


def _should_audit_member(name: str) -> bool:
    p = Path(name)
    suffix = p.suffix.lower()
    if suffix in _RECORD_STREAM_SUFFIXES:
        return True
    return p.name.lower() == "project.json"


def audit_jlc_project_format(path: Path) -> FormatAuditResult:
    """Audit a JLC EDA Pro `.eprj3` directory, `.epro2` archive, or single record file.

    Returns a structured `FormatAuditResult` with zero external dependencies beyond stdlib.
    """
    target = Path(path)
    if not target.exists():
        finding = FormatAuditFinding(
            severity="error",
            code="PATH_NOT_FOUND",
            message=f"Target path does not exist: {target.name}",
        )
        return FormatAuditResult(
            ok=False,
            path=target,
            files_checked=0,
            documents_checked=0,
            error_count=1,
            findings=[finding],
        )

    is_container = target.is_dir() or target.suffix.lower() in _ZIP_CONTAINER_SUFFIXES
    collector = _AuditCollector(path=target, is_container=is_container)

    scan_root = target
    if (
        target.is_file()
        and target.suffix.lower() == ".eprj3"
        and any((target.parent / sub).is_dir() for sub in ("sch", "pcb", "SCH", "PCB"))
    ):
        # A folder-format index file: audit the whole project folder it describes.
        scan_root = target.parent
        collector.is_container = True

    if scan_root.is_dir():
        candidates = sorted(
            (
                p
                for p in scan_root.rglob("*")
                if p.is_file()
                and _should_audit_member(p.name)
                # Skip hidden caches such as `.tmp/audit3d` and `.history`.
                and not any(part.startswith(".") for part in p.relative_to(scan_root).parts[:-1])
            ),
            key=lambda p: p.relative_to(scan_root).as_posix(),
        )
        if not candidates:
            collector.add(
                "error",
                "EMPTY_CONTAINER",
                "Directory contains no JLC EDA Pro project or document files.",
            )
        for file_path in candidates:
            rel = file_path.relative_to(scan_root).as_posix()
            if file_path.name.lower() == "project.json":
                _audit_json_index_file(file_path.read_bytes(), rel, collector)
            else:
                _audit_record_stream(_iter_file_lines(file_path), rel, collector)
    elif target.suffix.lower() in _ZIP_CONTAINER_SUFFIXES or zipfile.is_zipfile(target):
        try:
            from eprjphys.core.vault_crypto import board_zip_source

            with zipfile.ZipFile(board_zip_source(target), "r") as zf:
                infos = [info for info in zf.infolist() if not info.is_dir()]
                for info in infos:
                    _validate_zip_member(info.filename)
                selected = [info for info in infos if _should_audit_member(info.filename)]
                selected.sort(key=lambda info: info.filename)
                _check_zip_archive_metadata(selected)
                if not selected:
                    collector.add(
                        "error",
                        "EMPTY_CONTAINER",
                        "Archive contains no JLC EDA Pro project or document entries.",
                    )
                budget = _ZipByteBudget()
                for info in selected:
                    if Path(info.filename).name.lower() == "project.json":
                        raw = b"".join(_iter_guarded_zip_lines(zf, info, budget))
                        _audit_json_index_file(raw, info.filename, collector)
                    else:
                        _audit_record_stream(
                            _iter_guarded_zip_lines(zf, info, budget),
                            info.filename,
                            collector,
                        )
        except (zipfile.BadZipFile, ValueError) as exc:
            collector.add(
                "error",
                "INVALID_ARCHIVE",
                f"Failed to read archive safely: {exc}",
            )
    else:
        rel = target.name
        if target.name.lower() == "project.json":
            _audit_json_index_file(target.read_bytes(), rel, collector)
        else:
            _audit_record_stream(_iter_file_lines(target), rel, collector)

    _validate_cross_document_links(collector)

    collector.findings.sort(key=_finding_sort_key)
    err_count = sum(1 for f in collector.findings if f.severity.lower() == "error")
    warn_count = sum(1 for f in collector.findings if f.severity.lower() in {"warning", "warn"})
    info_count = sum(1 for f in collector.findings if f.severity.lower() == "info")

    if collector.seen_v4 and collector.seen_v3:
        fmt_ver: str | None = "mixed(v3+v4)"
    elif collector.seen_v4:
        fmt_ver = "v4"
    elif collector.seen_v3:
        fmt_ver = "v3"
    else:
        fmt_ver = None

    return FormatAuditResult(
        ok=(err_count == 0),
        path=target,
        format_version=fmt_ver,
        files_checked=collector.files_checked,
        documents_checked=len(collector.documents),
        error_count=err_count,
        warning_count=warn_count,
        info_count=info_count,
        findings=collector.findings,
    )
