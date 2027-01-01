"""Content-addressed canonical EDA archive unpacker for Hardware VCS.

Supports JLC EDA Pro (`.epro2`, `.zip`, `.eprj3`, `.epcb2`, `.epru`) and KiCad
(`.kicad_pcb`, `.kicad_pro`) boards strictly read-only, reusing `eprjphys.adapters`
and the JLC zip-bomb/zip-slip guards without duplicating archive security logic.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import zipfile
from collections.abc import Iterable
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_board_state import (
    PcbDocumentSelector as _PcbDocumentSelector,
)
from eprjphys.adapters.jlc_board_state import (
    contains_pcb as _contains_pcb,
)
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.adapters.jlc_records import RecordReader, decode_payload, record_place
from eprjphys.core.envelope import canonical_json
from eprjphys.core.ir import BoardGeometry, Point2D
from eprjphys.core.payload import PREC_MM, quantize_float
from eprjphys.core.units import OZ_TO_METERS
from eprjphys.core.vault_crypto import MAGIC_EPV1, open_board_stream
from eprjphys.core.zip_guard import (
    ZipByteBudget as _ZipByteBudget,
)
from eprjphys.core.zip_guard import (
    check_zip_archive_metadata as _check_zip_archive_metadata,
)
from eprjphys.core.zip_guard import (
    iter_guarded_zip_lines as _iter_guarded_zip_lines,
)
from eprjphys.core.zip_guard import (
    validate_zip_member as _validate_zip_member,
)
from eprjphys.vcs.semantic_diff_geometry import normalize_via_layers

SNAPSHOT_SCHEMA_VERSION: str = "eprjphys/vcs-snapshot/v1"

_HASH_CHUNK_BYTES: int = 64 * 1024
_JLC_SUFFIXES: frozenset[str] = frozenset({".epro2", ".zip", ".epcb2", ".epru"})
_KICAD_SUFFIXES: frozenset[str] = frozenset({".kicad_pcb", ".kicad_pro"})
_IPC2581_SUFFIXES: frozenset[str] = frozenset({".xml", ".cvg"})
_ODBPP_SUFFIXES: frozenset[str] = frozenset({".tgz", ".tar.gz"})

_CANONICAL_VOLATILE_KEYS: frozenset[str] = frozenset(
    {
        "source_path",
        "source_format",
        "source_sha256",
        "canonical_sha256",
        "timestamp",
        "timestamp_utc",
        "created_at",
        "created_at_utc",
        "extracted_at",
        "elapsed_ms",
        "duration_ms",
        "durationMs",
    }
)
_VOLATILE_JSON_TOKENS: tuple[str, ...] = tuple(f'"{k}":' for k in _CANONICAL_VOLATILE_KEYS)

_LCSC_ATTR_KEYS: tuple[str, ...] = (
    "supplier part",
    "lcsc",
    "lcsc part",
    "lcsc part #",
    "jlcpcb part #",
)
_MANUFACTURER_ATTR_KEYS: tuple[str, ...] = (
    "manufacturer",
    "mfr",
    "mfgr",
)
_MPN_ATTR_KEYS: tuple[str, ...] = (
    "manufacturer part",
    "mpn",
    "mfr part",
    "manufacturer part #",
)
_DNP_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "y", "dnp", "on"})
_BOM_FALSE_VALUES: frozenset[str] = frozenset(
    {"0", "false", "no", "n", "off", "dnp", "none", "exclude"}
)


def read_board_bytes(path: Path, *, vault_key: bytes | None = None) -> bytes:
    with open_board_stream(path, vault_key=vault_key) as stream:
        return stream.read()


@contextmanager
def materialized_board_path(board_path: str | Path, *, vault_key: bytes | None = None):
    path = Path(board_path)
    if path.is_file():
        with path.open("rb") as stream:
            sealed = stream.read(4) == MAGIC_EPV1
        if sealed:
            data = read_board_bytes(path, vault_key=vault_key)
            with tempfile.TemporaryDirectory(prefix="eprjphys_board_") as folder:
                tmp = Path(folder) / path.name
                tmp.write_bytes(data)
                yield tmp
            return
    yield path


def compute_file_sha256(path: str | Path, *, vault_key: bytes | None = None) -> str:
    """Compute a deterministic SHA-256 hex digest for a file or directory (read-only).

    For regular files, hashes exact raw bytes in 64 KiB chunks.
    For directories (such as `.eprj3` project folders), hashes a deterministic
    sorted manifest of `(relative_posix_path, byte_size, file_sha256)`.
    """
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"Board path does not exist: {target}")

    if target.is_file():
        digest = hashlib.sha256()
        with open_board_stream(target, vault_key=vault_key) as fh:
            while True:
                chunk = fh.read(_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    if target.is_dir():
        dir_digest = hashlib.sha256()
        files: list[Path] = []
        for p in target.rglob("*"):
            if p.is_symlink():
                raise ValueError(f"Symlink not allowed inside board directory: {p.name!r}")
            if p.is_file():
                files.append(p)
        files.sort(key=lambda p: p.relative_to(target).as_posix())
        for file_path in files:
            rel = file_path.relative_to(target).as_posix()
            size = file_path.stat().st_size
            file_sha = compute_file_sha256(file_path, vault_key=vault_key)
            dir_digest.update(f"{rel}\0{size}\0{file_sha}\n".encode())
        return dir_digest.hexdigest()

    raise ValueError(f"Unsupported board path type: {target}")


def _q(val: float | int, decimals: int = PREC_MM) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _q_point(pt: Point2D) -> list[float]:
    return [_q(pt[0]), _q(pt[1])]


def _q_ring(pts: Iterable[Point2D]) -> list[list[float]]:
    return [_q_point(pt) for pt in pts]


def _bbox_of_points(pts: list[list[float]]) -> list[float]:
    if not pts:
        return [0.0, 0.0, 0.0, 0.0]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [_q(min(xs)), _q(min(ys)), _q(max(xs)), _q(max(ys))]


def _normalize_angle_deg(angle: float) -> float:
    norm = float(angle) % 360.0
    q = _q(norm, PREC_MM)
    return 0.0 if q >= 360.0 else q


def _short_id(prefix: str, key_payload: Any, seen: dict[str, int]) -> str:
    # Geometry rows contain only quantized numbers and fixed string keys.
    encoded = json.dumps(key_payload, sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":"))
    if "-0.0" in encoded:
        encoded = canonical_json(key_payload)
    digest = hashlib.sha256(encoded.encode()).hexdigest()[:10]
    base = f"{prefix}_{digest}"
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}_{count}"


def _strip_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_volatile(v) for k, v in value.items() if k not in _CANONICAL_VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def _ring_key(pts: list[list[float]]) -> tuple[tuple[float, float], ...]:
    return tuple((pt[0], pt[1]) for pt in pts)


def canonicalize_snapshot_bytes(snapshot: dict[str, Any]) -> bytes:
    """Serialize the canonical engineering payload of *snapshot* to UTF-8 JSON bytes.

    Strips envelope and volatile metadata (`source_path`, `source_format`,
    `source_sha256`, `canonical_sha256`, timestamps, durations) so re-zipping,
    renaming, or timestamp churn on an unchanged board produces identical bytes.
    """
    if "geometry" in snapshot or "board_meta" in snapshot:
        core_keys = ("schema_version", "board_meta", "stackup", "bom", "netlist", "geometry")
        payload = {k: snapshot[k] for k in core_keys if k in snapshot}
        encoded = canonical_json(payload, assume_string_keys=True)
        if any(tok in encoded for tok in _VOLATILE_JSON_TOKENS):
            stripped = {k: _strip_volatile(snapshot[k]) for k in core_keys if k in snapshot}
            encoded = canonical_json(stripped, assume_string_keys=True)
        return encoded.encode("utf-8")
    payload = _strip_volatile(snapshot)
    return canonical_json(payload).encode("utf-8")


def _first_attr(attrs_ci: dict[str, str], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = attrs_ci.get(key, "").strip()
        if val:
            return val
    return ""


def _parse_dnp_flag(attrs_ci: dict[str, str]) -> bool:
    for key in ("dnp", "do not populate"):
        if key in attrs_ci:
            val = attrs_ci[key].strip().lower()
            if val in _DNP_TRUE_VALUES:
                return True
    for key in ("add into bom", "bom", "populate", "in bom"):
        if key in attrs_ci:
            val = attrs_ci[key].strip().lower()
            if val in _BOM_FALSE_VALUES:
                return True
    return False


class _JlcMetadataScanner:
    """Lightweight read-only scanner for JLC DOCHEAD inventory & extended BOM ATTRs."""

    def __init__(self, *, pcb_ordinal: int | None = None) -> None:
        self.section_inventory: dict[str, int] = {
            "FOOTPRINT": 0,
            "PCB": 0,
            "SCH": 0,
            "SYMBOL": 0,
        }
        self._pcb_ordinal = pcb_ordinal
        self._comp_inline_attrs: dict[str, dict[str, str]] = {}
        self._attr_records: dict[str, tuple[str, str, str]] = {}

    def ingest_stream(
        self,
        stream: Iterable[bytes],
        *,
        default_doc_type: str | None,
        member: str = "",
        pcb_ordinal: int | None = None,
    ) -> None:
        requested_ordinal = self._pcb_ordinal if pcb_ordinal is None else pcb_ordinal
        pcbs = _PcbDocumentSelector(requested_ordinal)
        current_doc_type = default_doc_type
        active_pcb = default_doc_type == "PCB" and pcbs.selected == 1

        for line_no, rec_type, rec_id, raw in RecordReader(stream, member=member):
            if rec_type == "DOCHEAD":
                _, payload = decode_payload(raw, place=record_place(member, line_no, rec_type))
                if isinstance(payload, dict):
                    doc_type = str(payload.get("docType") or "").strip().upper()
                    current_doc_type = doc_type or current_doc_type
                    if current_doc_type:
                        self.section_inventory[current_doc_type] = (
                            self.section_inventory.get(current_doc_type, 0) + 1
                        )
                    if doc_type == "PCB":
                        doc_uuid = str(payload.get("uuid") or "").strip()
                        ordinal, is_extra = pcbs.open(doc_uuid)
                        if is_extra and not self._comp_inline_attrs:
                            self._attr_records.clear()
                            pcbs.selected = ordinal
                        active_pcb = ordinal == pcbs.selected
                    elif doc_type:
                        active_pcb = False
                continue

            if current_doc_type:
                self.section_inventory[current_doc_type] = (
                    self.section_inventory.get(current_doc_type, 0) + 1
                )

            if current_doc_type != "PCB" or not active_pcb or rec_type not in ("COMPONENT", "ATTR"):
                continue

            place = record_place(member, line_no, rec_type, rec_id)
            is_tomb, payload = decode_payload(raw, place=place)
            if rec_type == "COMPONENT":
                comp_id = str(rec_id)
                if is_tomb:
                    self._comp_inline_attrs.pop(comp_id, None)
                elif isinstance(payload, dict) and comp_id:
                    inline = payload.get("attrs")
                    if isinstance(inline, dict):
                        self._comp_inline_attrs[comp_id] = {
                            str(k): str(v) for k, v in inline.items() if v is not None
                        }
                    else:
                        self._comp_inline_attrs.setdefault(comp_id, {})
            else:
                rid = str(rec_id)
                if is_tomb:
                    self._attr_records.pop(rid, None)
                elif isinstance(payload, dict) and rid:
                    parent_id = str(payload.get("parentId") or "")
                    key_name = str(payload.get("key") or "")
                    raw_val = payload.get("value")
                    val_str = "" if raw_val is None else str(raw_val)
                    if parent_id and key_name:
                        self._attr_records[rid] = (parent_id, key_name, val_str)

    def build_component_extensions(self) -> dict[str, dict[str, Any]]:
        merged: dict[str, dict[str, str]] = {}
        for comp_id, inline in self._comp_inline_attrs.items():
            merged[comp_id] = {k.strip().lower(): v for k, v in inline.items()}
        for parent_id, key_name, val_str in self._attr_records.values():
            bucket = merged.setdefault(parent_id, {})
            bucket[key_name.strip().lower()] = val_str

        out: dict[str, dict[str, Any]] = {}
        for comp_id, attrs_ci in merged.items():
            out[comp_id] = {
                "lcsc_part": _first_attr(attrs_ci, _LCSC_ATTR_KEYS),
                "manufacturer": _first_attr(attrs_ci, _MANUFACTURER_ATTR_KEYS),
                "mpn": _first_attr(attrs_ci, _MPN_ATTR_KEYS),
                "dnp": _parse_dnp_flag(attrs_ci),
                "part_class": attrs_ci.get("jlcpcb part class", "").strip(),
            }
        return out


def _select_epru_file(epru_files: list[Path]) -> Path | None:
    if not epru_files:
        return None
    candidates = sorted(epru_files, key=lambda p: p.stat().st_size, reverse=True)
    if len(candidates) == 1:
        return candidates[0]
    for candidate in candidates:
        with candidate.open("rb") as fh:
            if _contains_pcb(fh):
                return candidate
    return None


def _select_epru_zip_member(
    zf: zipfile.ZipFile,
    epru_members: list[zipfile.ZipInfo],
    epcb_members: list[zipfile.ZipInfo],
    budget: _ZipByteBudget,
) -> zipfile.ZipInfo | None:
    if not epru_members:
        return None
    if len(epru_members) == 1 and not epcb_members:
        return epru_members[0]
    _check_zip_archive_metadata(epru_members)
    for info in sorted(epru_members, key=lambda i: i.file_size, reverse=True):
        with closing(_iter_guarded_zip_lines(zf, info, budget)) as stream:
            if _contains_pcb(stream):
                return info
    return None


def _scan_jlc_metadata(
    target: Path,
    *,
    pcb_ordinal: int | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    scanner = _JlcMetadataScanner(pcb_ordinal=pcb_ordinal)

    if target.is_dir():
        epcb_files = sorted(target.rglob("*.epcb2"))
        if not epcb_files:
            epru_files = sorted(target.rglob("*.epru"))
            primary = _select_epru_file(epru_files)
            if primary is not None:
                with primary.open("rb") as fh:
                    scanner.ingest_stream(fh, default_doc_type=None, member=primary.name)
        else:
            for pattern, doc_type in (
                ("*.esym2", "SYMBOL"),
                ("*.esch2", "SCH"),
                ("*.efoo2", "FOOTPRINT"),
            ):
                for member_file in sorted(target.rglob(pattern)):
                    with member_file.open("rb") as fh:
                        scanner.ingest_stream(
                            fh, default_doc_type=doc_type, member=member_file.name
                        )
            primary = max(epcb_files, key=lambda p: p.stat().st_size)
            with primary.open("rb") as fh:
                scanner.ingest_stream(fh, default_doc_type="PCB", member=primary.name)
    elif target.suffix.lower() in (".epro2", ".zip"):
        with zipfile.ZipFile(target, "r") as zf:
            infos = zf.infolist()
            epru_members, epcb_members = [], []
            for info in infos:
                _validate_zip_member(info.filename)
                name = info.filename.lower()
                if name.endswith(".epru"):
                    epru_members.append(info)
                elif name.endswith(".epcb2"):
                    epcb_members.append(info)
            budget = _ZipByteBudget()
            primary_epru = _select_epru_zip_member(zf, epru_members, epcb_members, budget)
            if primary_epru is not None:
                _check_zip_archive_metadata([primary_epru])
                scanner.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary_epru, budget),
                    default_doc_type=None,
                    member=primary_epru.filename,
                )
            elif epcb_members:
                primary_info = max(epcb_members, key=lambda i: i.file_size)
                esym_members = [i for i in infos if i.filename.lower().endswith(".esym2")]
                esch_members = [i for i in infos if i.filename.lower().endswith(".esch2")]
                efoo_members = [i for i in infos if i.filename.lower().endswith(".efoo2")]
                selected = [*esym_members, *esch_members, *efoo_members, primary_info]
                _check_zip_archive_metadata(selected)
                for group, doc_type in (
                    (esym_members, "SYMBOL"),
                    (esch_members, "SCH"),
                    (efoo_members, "FOOTPRINT"),
                ):
                    for info in sorted(group, key=lambda i: PurePosixPath(i.filename).as_posix()):
                        scanner.ingest_stream(
                            _iter_guarded_zip_lines(zf, info, budget),
                            default_doc_type=doc_type,
                            member=info.filename,
                        )
                scanner.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary_info, budget),
                    default_doc_type="PCB",
                    member=primary_info.filename,
                )
    else:
        default_doc = None if target.suffix.lower() == ".epru" else "PCB"
        with target.open("rb") as fh:
            scanner.ingest_stream(fh, default_doc_type=default_doc, member=target.name)

    ordered_inventory = {k: scanner.section_inventory[k] for k in sorted(scanner.section_inventory)}
    return scanner.build_component_extensions(), ordered_inventory


def _detect_source_format(target: Path, board: BoardGeometry) -> str:
    low_name = target.name.lower()
    suffix = ".tar.gz" if low_name.endswith(".tar.gz") else target.suffix.lower()
    if board.source_eda == "ipc2581" or suffix in _IPC2581_SUFFIXES:
        return "ipc2581"
    if board.source_eda == "odbpp" or suffix in _ODBPP_SUFFIXES:
        return "odbpp"
    if board.source_eda == "kicad" or suffix in _KICAD_SUFFIXES:
        return "kicad-pcb"
    if target.is_dir():
        return "jlc-eprj3"
    if suffix == ".epro2":
        return "jlc-epro2"
    if suffix == ".zip":
        return "jlc-zip"
    if suffix == ".epcb2":
        return "jlc-epcb2"
    if suffix == ".epru":
        return "jlc-epru"
    return board.source_eda or "unknown"


def _is_jlc_source(target: Path, board: BoardGeometry) -> bool:
    low_name = target.name.lower()
    suffix = ".tar.gz" if low_name.endswith(".tar.gz") else target.suffix.lower()
    if (
        board.source_eda in {"kicad", "ipc2581", "odbpp"}
        or suffix in _KICAD_SUFFIXES
        or suffix in _IPC2581_SUFFIXES
        or suffix in _ODBPP_SUFFIXES
    ):
        return False
    if target.is_dir():
        return any(target.rglob("*.epcb2")) or any(target.rglob("*.epru"))
    return suffix in _JLC_SUFFIXES or board.source_eda.startswith("jlc")


def _via_layer_span(
    start_layer: str,
    end_layer: str,
    copper_order: list[str],
) -> list[str]:
    return normalize_via_layers(
        start_layer=start_layer,
        end_layer=end_layer,
        copper_order=copper_order,
    )


def _build_stackup(board: BoardGeometry) -> list[dict[str, Any]]:
    ordered = sorted(board.stackup, key=lambda item: (item.index, item.name))
    result: list[dict[str, Any]] = []
    for layer in ordered:
        thickness_mm = _q(layer.thickness_m * 1000.0, decimals=4)
        copper_oz = (
            _q(layer.thickness_m / OZ_TO_METERS, decimals=3) if layer.kind == "copper" else None
        )
        er = _q(layer.permittivity, decimals=3) if layer.permittivity is not None else None
        result.append(
            {
                "name": layer.name,
                "kind": layer.kind,
                "thickness_mm": thickness_mm,
                "copper_oz": copper_oz,
                "er": er,
            }
        )
    return result


def _build_bom(
    board: BoardGeometry,
    comp_ext: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for comp in board.components:
        ext = comp_ext.get(comp.component_id, {})
        part_class = comp.part_class or str(ext.get("part_class") or "")
        items.append(
            {
                "refdes": comp.refdes,
                "value": comp.value,
                "footprint": comp.footprint,
                "part_class": part_class,
                "lcsc_part": str(ext.get("lcsc_part") or ""),
                "manufacturer": str(ext.get("manufacturer") or ""),
                "mpn": str(ext.get("mpn") or ""),
                "dnp": bool(comp.dnp) or bool(ext.get("dnp", False)),
                "x_mm": _q(comp.x_mm),
                "y_mm": _q(comp.y_mm),
                "rotation_deg": _normalize_angle_deg(comp.angle_deg),
                "layer": comp.layer,
            }
        )
    items.sort(key=lambda item: (item["refdes"], item["layer"], item["x_mm"], item["y_mm"]))
    return items


def _build_netlist(board: BoardGeometry) -> dict[str, list[str]]:
    pins_by_net: dict[str, set[str]] = {net: set() for net in board.nets if net}
    for idx, pad in enumerate(board.pads):
        if not pad.net:
            continue
        if pad.refdes and pad.pin:
            pin_label = f"{pad.refdes}.{pad.pin}"
        elif pad.refdes:
            pin_label = pad.refdes
        elif pad.pin:
            pin_label = pad.pin
        else:
            pin_label = f"pad_{idx}"
        pins_by_net.setdefault(pad.net, set()).add(pin_label)
    return {net: sorted(pins) for net, pins in sorted(pins_by_net.items())}


def _build_geometry(board: BoardGeometry) -> dict[str, Any]:
    copper_order = [layer.name for layer in board.copper_layers()]

    # Outline: exterior ring first, then deterministically sorted cutouts.
    outline: list[list[list[float]]] = []
    if board.outline and board.outline.exterior_mm:
        outline.append(_q_ring(board.outline.exterior_mm))
        cutouts = [_q_ring(ring) for ring in board.outline.cutouts_mm if ring]
        cutouts.sort()
        outline.extend(cutouts)

    # Traces: canonicalize endpoint order for 2-point segments so reversed segments match.
    trace_rows: list[dict[str, Any]] = []
    for tr in board.traces:
        p1 = _q_point(tr.start_mm)
        p2 = _q_point(tr.end_mm)
        pts = [p1, p2] if p1 <= p2 else [p2, p1]
        trace_rows.append(
            {
                "net": tr.net,
                "layer": tr.layer,
                "width_mm": _q(tr.width_mm),
                "points": pts,
            }
        )
    trace_rows.sort(key=lambda r: (r["layer"], r["net"], r["width_mm"], r["points"]))
    seen_traces: dict[str, int] = {}
    traces = [
        {
            "id": _short_id("tr", row, seen_traces),
            **row,
        }
        for row in trace_rows
    ]

    # Vias
    via_rows: list[dict[str, Any]] = []
    for via in board.vias:
        via_rows.append(
            {
                "net": via.net,
                "x_mm": _q(via.x_mm),
                "y_mm": _q(via.y_mm),
                "drill_mm": _q(via.drill_mm),
                "outer_mm": _q(via.pad_mm),
                "layers": _via_layer_span(via.start_layer, via.end_layer, copper_order),
            }
        )
    via_rows.sort(
        key=lambda r: (r["net"], r["x_mm"], r["y_mm"], r["drill_mm"], r["outer_mm"], r["layers"])
    )
    seen_vias: dict[str, int] = {}
    vias = [
        {
            "id": _short_id("via", row, seen_vias),
            **row,
        }
        for row in via_rows
    ]

    # Pads
    pad_rows: list[dict[str, Any]] = []
    for pad in board.pads:
        pad_polys: list[dict[str, Any]] = []
        for cp in getattr(pad, "copper_polygons", ()) or ():
            ext = _q_ring(cp.exterior_mm)
            if not ext:
                continue
            holes = sorted(
                [hr for hr in (_q_ring(h) for h in (cp.holes_mm or ())) if hr]
            )
            poly_entry: dict[str, Any] = {"points": ext}
            if holes:
                poly_entry["holes"] = holes
            pad_polys.append(poly_entry)
        pad_polys.sort(key=lambda item: (item["points"], item.get("holes", [])))
        pad_row: dict[str, Any] = {
            "refdes": pad.refdes,
            "pin": pad.pin,
            "net": pad.net,
            "layer": pad.layer,
            "x_mm": _q(pad.x_mm),
            "y_mm": _q(pad.y_mm),
            "w_mm": _q(pad.width_mm),
            "h_mm": _q(pad.height_mm),
            "drill_mm": _q(pad.drill_mm),
            "plated": bool(pad.plated),
        }
        if pad_polys:
            pad_row["copper_polygons"] = pad_polys
        pad_rows.append(pad_row)
    pad_rows.sort(
        key=lambda r: (
            r["refdes"],
            r["pin"],
            r["layer"],
            r["net"],
            r["x_mm"],
            r["y_mm"],
            r["w_mm"],
            r["h_mm"],
            r["drill_mm"],
            r["plated"],
            len(r.get("copper_polygons", ())),
        )
    )
    seen_pads: dict[str, int] = {}
    pads = [
        {
            "id": _short_id("pad", row, seen_pads),
            **row,
        }
        for row in pad_rows
    ]

    # Pours: preserve both declared PourRegion boundaries and actual poured/split CopperPolygons
    # (including interior cutouts/holes_mm), de-duplicating only exact identical solid rings.
    pour_rows: list[dict[str, Any]] = []
    seen_pour_rings: set[
        tuple[
            str,
            str,
            tuple[tuple[float, float], ...],
            tuple[tuple[tuple[float, float], ...], ...],
        ]
    ] = set()
    for poly in board.polygons:
        pts = _q_ring(poly.exterior_mm)
        if not pts:
            continue
        holes = sorted(
            [hr for hr in (_q_ring(h) for h in (poly.holes_mm or ())) if hr]
        )
        pour_entry: dict[str, Any] = {
            "net": poly.net,
            "layer": poly.layer,
            "bbox_mm": _bbox_of_points(pts),
            "points": pts,
        }
        if holes:
            pour_entry["holes"] = holes
        pts_key = _ring_key(pts)
        holes_key = tuple(_ring_key(h) for h in holes)
        dedup_key = (poly.layer, poly.net, pts_key, holes_key)
        if dedup_key in seen_pour_rings:
            continue
        seen_pour_rings.add(dedup_key)
        pour_rows.append(pour_entry)
        for hole, hole_ring_key in zip(holes, holes_key, strict=True):
            cutout_net = f"{poly.net}#cutout"
            hole_key = (poly.layer, cutout_net, hole_ring_key, ())
            if hole_key not in seen_pour_rings:
                seen_pour_rings.add(hole_key)
                pour_rows.append(
                    {
                        "net": cutout_net,
                        "layer": poly.layer,
                        "bbox_mm": _bbox_of_points(hole),
                        "points": hole,
                    }
                )
    for pour in board.pours:
        pts = _q_ring(pour.exterior_mm)
        if not pts:
            continue
        dedup_key = (pour.layer, pour.net, _ring_key(pts), ())
        if dedup_key in seen_pour_rings:
            continue
        seen_pour_rings.add(dedup_key)
        pour_rows.append(
            {
                "net": pour.net,
                "layer": pour.layer,
                "bbox_mm": _bbox_of_points(pts),
                "points": pts,
            }
        )
    pour_rows.sort(
        key=lambda r: (r["layer"], r["net"], r["bbox_mm"], r["points"], r.get("holes", []))
    )
    seen_pours: dict[str, int] = {}
    pours = [
        {
            "id": _short_id("pour", row, seen_pours),
            **row,
        }
        for row in pour_rows
    ]

    # Keepouts
    keepout_rows: list[dict[str, Any]] = []
    for ko in board.keepouts:
        pts = _q_ring(ko.exterior_mm)
        if not pts:
            continue
        keepout_rows.append(
            {
                "layer": ko.layer,
                "points": pts,
            }
        )
    keepout_rows.sort(key=lambda r: (r["layer"], r["points"]))
    seen_keepouts: dict[str, int] = {}
    keepouts = [
        {
            "id": _short_id("ko", row, seen_keepouts),
            **row,
        }
        for row in keepout_rows
    ]

    return {
        "outline": outline,
        "traces": traces,
        "vias": vias,
        "pads": pads,
        "pours": pours,
        "keepouts": keepouts,
    }


def extract_board_bom(
    target: Path,
    board: BoardGeometry,
    *,
    pcb_ordinal: int | None = None,
) -> list[dict[str, Any]]:
    """Read only the metadata needed to enrich an already parsed board's BOM."""
    comp_ext = (
        _scan_jlc_metadata(target, pcb_ordinal=pcb_ordinal)[0]
        if _is_jlc_source(target, board)
        else {}
    )
    return _build_bom(board, comp_ext)


def extract_board_snapshot(
    board_path: str | Path,
    *,
    vault_key: bytes | None = None,
    board=None,
    source_digest: str | None = None,
    pcb_ordinal: int | None = None,
) -> dict[str, Any]:
    with materialized_board_path(board_path, vault_key=vault_key) as path:
        return _extract_snapshot(
            path,
            board=board,
            source_digest=source_digest,
            pcb_ordinal=pcb_ordinal,
        )


def _extract_snapshot(
    board_path: str | Path,
    *,
    board=None,
    source_digest=None,
    pcb_ordinal: int | None = None,
) -> dict[str, Any]:
    """Extract a deterministic, canonical JSON-serializable VCS snapshot from a board.

    Strictly read-only on `board_path`. Supports JLC EDA Pro archives/folders/files
    (`.epro2`, `.zip`, `.eprj3`, `.epcb2`, `.epru`) and KiCad (`.kicad_pcb`, `.kicad_pro`).
    """
    target = Path(board_path)
    if not target.exists():
        raise FileNotFoundError(f"Board path does not exist: {target}")

    source_sha256 = source_digest or compute_file_sha256(target)
    if board is None:
        if pcb_ordinal is not None and target.suffix.lower() not in _KICAD_SUFFIXES:
            board = load_jlc_board(target, pcb_ordinal=pcb_ordinal)
        else:
            board = load_board(target)
    source_format = _detect_source_format(target, board)

    if _is_jlc_source(target, board):
        comp_ext, section_inventory = _scan_jlc_metadata(target, pcb_ordinal=pcb_ordinal)
    else:
        comp_ext = {}
        unique_fps = {c.footprint for c in board.components if c.footprint}
        section_inventory = {
            "FOOTPRINT": len(unique_fps),
            "PCB": 1,
            "SCH": 0,
            "SYMBOL": 0,
        }

    stackup = _build_stackup(board)
    bom = _build_bom(board, comp_ext)
    netlist = _build_netlist(board)
    geometry = _build_geometry(board)

    raw_bbox = board.bounding_box_mm()
    if raw_bbox is None:
        bbox_mm = [0.0, 0.0, 0.0, 0.0]
        width_mm = 0.0
        height_mm = 0.0
    else:
        bbox_mm = [_q(raw_bbox[0]), _q(raw_bbox[1]), _q(raw_bbox[2]), _q(raw_bbox[3])]
        width_mm = _q(bbox_mm[2] - bbox_mm[0])
        height_mm = _q(bbox_mm[3] - bbox_mm[1])

    board_meta: dict[str, Any] = {
        "name": board.name,
        "layer_count": len(board.copper_layers()),
        "bbox_mm": bbox_mm,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "track_count": len(geometry["traces"]),
        "via_count": len(geometry["vias"]),
        "pad_count": len(geometry["pads"]),
        "pour_count": len(geometry["pours"]),
        "component_count": len(bom),
        "net_count": len(netlist),
        "section_inventory": section_inventory,
        "parse_warnings": sorted(board.parse_warnings),
    }

    snapshot: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "source_path": target.name,
        "source_format": source_format,
        "source_sha256": source_sha256,
        "canonical_sha256": "",
        "board_meta": board_meta,
        "stackup": stackup,
        "bom": bom,
        "netlist": netlist,
        "geometry": geometry,
    }
    has_sch_sections = (
        section_inventory.get("SCH", 0) > 0 or section_inventory.get("SCH_PAGE", 0) > 0
    )
    if _is_jlc_source(target, board) and has_sch_sections:
        from eprjphys.vcs.semantic_diff_snapshot import load_optional_schematic_snapshot

        sch_dict = load_optional_schematic_snapshot(target, board=board)
        if sch_dict is not None:
            snapshot["schematic"] = sch_dict
    canonical_bytes = canonicalize_snapshot_bytes(snapshot)
    snapshot["canonical_sha256"] = hashlib.sha256(canonical_bytes).hexdigest()
    return snapshot


__all__ = [
    "SNAPSHOT_SCHEMA_VERSION",
    "canonicalize_snapshot_bytes",
    "compute_file_sha256",
    "extract_board_snapshot",
]
