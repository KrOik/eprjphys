"""Dual-path JLC EDA Pro schematic pinout & universal netlist extractor.

Supports three extraction paths (mirroring JLCEDA-MCP reliability):
1. Authoritative EDA host netlist JSON (``eda.sch_ManufactureData.getNetlistFile()``)
   and optional live ``sch_PrimitiveComponent`` + ``sch_PrimitiveWire`` fallback.
2. Offline project archive / directory parsing (``.epro2`` / ``.epru`` / ``.zip`` /
   ``.eprj3`` / ``.esch2``): parses ``SYMBOL``, ``DEVICE``, ``SCH_PAGE``, and
   ``INSTANCE`` JSON-lines records, applies component rotation/mirror transforms to
   symbol pin tips, and runs spatial coordinate clustering + Union-Find connectivity
   across wires, junctions, net labels, power flags, and cross-page ports.
3. PCB pad-net fallback (``.epcb2`` / ``.kicad_pcb`` / PCB-only ``.epro2``) and
   optional schematic-vs-PCB pin parity check when both schematic and PCB exist.

Geometry/transform helpers live in `jlc_schematic_geom.py`, streaming archive parsing in
`jlc_schematic_parser.py`, and netlist/Protel2/parity helpers in `jlc_schematic_netlist.py`.
All historical helpers stay importable from this module.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import tempfile
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from eprjphys.adapters.jlc_eprj3 import (
    PCBSource,
    _check_zip_archive_metadata,
    _is_jlc_zip_file,
    _iter_guarded_zip_lines,
    _scan_jlc_pcb_stream,
    _validate_zip_member,
    _ZipByteBudget,
    load_jlc_board,
    lookup_loaded_board_id,
)
from eprjphys.adapters.jlc_records import parse_record
from eprjphys.adapters.jlc_schematic_geom import (
    _ELECTRICAL_TYPE_MAP,
    _LAYOUT_RECORDS_BY_DOCUMENT,
    _PAGE_LAYOUT_RECORDS,
    _PAGE_RECORDS,
    _RECORDS_BY_DOCUMENT,
    _SNAP_TOLERANCE,
    _compute_symbol_bbox,
    _estimate_text_bbox,
    _extract_device_uuid_from_attrs,
    _extract_dots_points,
    _extract_text_scalar,
    _extract_wire_polylines,
    _norm_bbox,
    _normalize_electrical_type,
    _PageComp,
    _rect_record_bbox,
    _safe_float,
    _strip_multipart_suffix,
    _SymbolDef,
    _SymbolPinDef,
    _transform_local_point,
    _transform_pin_tip,
    _UnionFind,
)
from eprjphys.adapters.jlc_schematic_netlist import (
    _board_pins,
    _compute_pcb_parity,
    _netlist_to_layout_snapshot,
    board_pins,
    classify_pcb_net_mismatches,
    compute_pcb_parity,
    extract_pinout_from_eda_netlist,
    parse_protel2_netlist_pins,
)
from eprjphys.adapters.jlc_schematic_parser import (
    _iter_archive_record_streams,
    _page_labels,
    _parse_jlc_schematic_documents,
    _read_project_index,
    _text_of,
    _wanted_records,
)
from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import (
    PinRecord,
    ProjectPinNetlist,
    build_project_pin_netlist,
    natural_sort_key,
)
from eprjphys.core.schematic_ir import SchematicLayoutSnapshot


def _extract_pcb_fallback_pins(
    source: Path | bytes,
    *,
    filename: str | None = None,
    pcb_aliases: dict[str, str] | None = None,
) -> list[PinRecord]:
    """Fallback: extract pad-level pinout from PCB geometry when no schematic pages exist."""
    tmp_path: Path | None = None
    try:
        if isinstance(source, bytes):
            suffix = Path(filename or "board.epro2").suffix or ".epro2"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                tf.write(source)
                tmp_path = Path(tf.name)
        path = tmp_path if tmp_path else Path(source)
        board = load_kicad_board(path) if path.suffix.lower() in {".kicad_pro", ".kicad_pcb"} else load_jlc_board(path)
    except Exception:
        return []
    finally:
        if tmp_path is not None and tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()

    if pcb_aliases is not None:
        pcb_aliases.update(board.net_aliases)
    return _board_pins(board)


def _pinout_documents(source: Path | bytes) -> list[PCBSource]:
    """Use PCB discovery order even for sealed uploads without a filesystem path."""
    if isinstance(source, Path):
        from eprjphys.adapters.pcb_documents import pcb_documents

        return [doc for doc in pcb_documents(source) if not doc.kicad] if source.exists() else []
    if not zipfile.is_zipfile(io.BytesIO(source)):
        return list(_scan_jlc_pcb_stream(io.BytesIO(source), None, standalone=False))
    # The schematic stream deliberately skips .epcb2 members. Read PCB
    # metadata separately with the same ZIP guards as load_jlc_board.
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        infos = archive.infolist()
        for item in infos:
            _validate_zip_member(item.filename)
        budget = _ZipByteBudget()
        for suffix in (".epru", ".epcb2"):
            members = [i for i in infos if i.filename.lower().endswith(suffix)]
            _check_zip_archive_metadata(members)
            docs = [
                doc
                for item in members
                for doc in _scan_jlc_pcb_stream(
                    _iter_guarded_zip_lines(archive, item, budget),
                    item.filename,
                    standalone=suffix == ".epcb2",
                )
            ]
            if docs:
                return docs
    return []


def _infer_schematic_board_id(
    board: BoardGeometry | None,
    source: Path | bytes,
) -> str | None:
    """Resolve the JLC `META.board` id for *board* so multi-variant schematics never collide."""
    if board is None:
        return None
    cached = lookup_loaded_board_id(source, board)
    if cached:
        return cached
    docs = _pinout_documents(source)
    if docs:
        if len(docs) == 1:
            return (docs[0].board_id or "").strip() or None
        n_comp = len(board.components)
        exact = [
            d
            for d in docs
            if d.title == board.name and (d.components is None or d.components == n_comp)
        ]
        if len(exact) == 1:
            return (exact[0].board_id or "").strip()
        by_title = [d for d in docs if d.title == board.name]
        if len(by_title) == 1:
            return (by_title[0].board_id or "").strip()
        # Empty means a multi-PCB selection without a unique schematic.
        # None denotes a legacy single board where unscoped sheets are valid.
        return ""
    return None


def enrich_component_fields(board: BoardGeometry, source: Path | bytes) -> None:
    """Join sanitized schematic fields by designator while retaining PCB overrides."""
    inferred_board = _infer_schematic_board_id(board, source)
    if inferred_board == "":
        return
    devices: dict[str, dict[str, str]] = {}
    pins, _, _ = _parse_jlc_schematic_documents(
        _iter_archive_record_streams(source),
        devices,
        schematic_board=inferred_board,
    )
    if inferred_board and not pins and not devices and len(_pinout_documents(source)) == 1:
        devices = {}
        pins, _, _ = _parse_jlc_schematic_documents(
            _iter_archive_record_streams(source), devices
        )
    _apply_component_fields(board, pins, devices)


def _apply_component_fields(board, pins, devices):
    """Share the same selected schematic metadata between archive and HTTP imports."""
    names: dict[str, dict[str, str]] = {}
    types: dict[str, dict[str, str]] = {}
    for pin in pins:
        if pin.no_connect:
            continue
        if pin.pin_name:
            names.setdefault(pin.designator, {})[pin.pin_number] = pin.pin_name
        if pin.electrical_type != "unspecified":
            types.setdefault(pin.designator, {})[pin.pin_number] = pin.electrical_type
    if devices or names or types:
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


def with_pcb_parity(netlist: ProjectPinNetlist, board: BoardGeometry) -> ProjectPinNetlist:
    """Compare cached schematic pins to an already parsed board, without opening the archive."""
    if netlist.source_kind == "jlc_epro2_schematic" and (pins := _board_pins(board)):
        return replace(
            netlist,
            pcb_parity=_compute_pcb_parity(
                netlist.iter_pins(include_duplicates=True), pins,
                net_aliases=netlist.net_aliases, pcb_aliases=board.net_aliases,
            ),
        )
    return netlist


def extract_project_pinout(
    source: Path | str | bytes,
    *,
    filename: str | None = None,
    project_name: str | None = None,
    include_pcb_parity: bool = True,
    board: BoardGeometry | None = None,
    board_loader: Callable[[], BoardGeometry | None] | None = None,
    page_pins: list[PinRecord] | None = None,
    enrich_board: bool = False,
    schematic_board: str | None = None,
) -> ProjectPinNetlist:
    """Extract universal pinout & netlist from ``.epro2``/``.eprj3``/``.esch2`` or EDA netlist."""
    src_obj: Path | bytes = Path(source) if isinstance(source, str) else source
    resolved_name = (
        project_name
        or (Path(filename).stem if filename else None)
        or (src_obj.stem if isinstance(src_obj, Path) else "project")
    )

    # 1. If input is a JSON file/bytes containing EDA getNetlistFile() export, parse directly.
    raw_json_obj: dict[str, Any] | None = None
    if isinstance(src_obj, bytes) and not zipfile.is_zipfile(io.BytesIO(src_obj)):
        stripped = src_obj[3:].lstrip() if src_obj.startswith(b"\xef\xbb\xbf") else src_obj.lstrip()
        if stripped.startswith(b"{"):
            try:
                parsed = json.loads(stripped.decode("utf-8-sig"))
                if isinstance(parsed, dict) and (
                    "components" in parsed or "primitive_pins" in parsed
                ):
                    raw_json_obj = parsed
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
    elif isinstance(src_obj, Path) and src_obj.is_file() and src_obj.suffix.lower() == ".json":
        parsed = json.loads(src_obj.read_text(encoding="utf-8-sig"))
        if isinstance(parsed, dict) and ("components" in parsed or "primitive_pins" in parsed):
            raw_json_obj = parsed

    if raw_json_obj is not None:
        return extract_pinout_from_eda_netlist(
            raw_json_obj,
            project_name=resolved_name,
            source_kind="jlc_eda_netlist",
        )

    # 2. Parse JLC schematic archive / directory / .esch2
    effective_board = schematic_board
    inferred_board: str | None = None
    if effective_board is None and board is not None:
        inferred_board = _infer_schematic_board_id(board, src_obj)
        effective_board = inferred_board
    streams = (
        iter(()) if effective_board == ""
        else _iter_archive_record_streams(src_obj, filename=filename)
    )
    devices: dict[str, dict[str, str]] = {}
    net_aliases: dict[str, str] = {}
    sch_pins, page_titles, warnings = _parse_jlc_schematic_documents(
        streams,
        devices,
        unique_labels=page_pins is not None,
        schematic_board=effective_board,
        infer_single_board=effective_board is None and board_loader is None and board is None,
        net_aliases=net_aliases,
    )
    if inferred_board and not sch_pins and len(_pinout_documents(src_obj)) == 1:
        # Auto-inferred board_id matched no schematic (e.g. unlinked single schematic); fall back.
        devices = {}
        net_aliases = {}
        sch_pins, page_titles, warnings = _parse_jlc_schematic_documents(
            _iter_archive_record_streams(src_obj, filename=filename),
            devices,
            unique_labels=page_pins is not None,
            schematic_board=None,
            net_aliases=net_aliases,
        )
    if enrich_board and board is not None:
        _apply_component_fields(board, sch_pins, devices)
    if page_pins is not None and len(page_titles) > 1:
        # A directory may need more rows than a canonical electrical netlist.
        # Hand off the already parsed records without scanning the archive again.
        page_pins.extend(sch_pins)

    pcb_aliases: dict[str, str] = {}

    def fallback() -> list[PinRecord]:
        if board is not None:
            pcb_aliases.update(board.net_aliases)
            return _board_pins(board)
        if board_loader is not None:
            loaded = board_loader()
            if loaded is None:
                return []
            pcb_aliases.update(loaded.net_aliases)
            return _board_pins(loaded)
        return _extract_pcb_fallback_pins(src_obj, filename=filename, pcb_aliases=pcb_aliases)

    if sch_pins:
        netlist = build_project_pin_netlist(
            sch_pins,
            project_name=resolved_name,
            source_kind="jlc_epro2_schematic",
            pages=page_titles,
            parse_warnings=warnings,
            devices=devices,
            net_aliases=net_aliases,
        )
        if include_pcb_parity and (pcb_pins := fallback()):
            return replace(
                netlist,
                pcb_parity=_compute_pcb_parity(
                    sch_pins, pcb_pins, net_aliases=net_aliases, pcb_aliases=pcb_aliases
                ),
            )
        return netlist

    # 3. PCB-only fallback when archive contains no schematic sheets
    pcb_pins = fallback()
    if pcb_pins:
        warnings.append(
            "No linked schematic sheets; using only the selected PCB pads."
            if effective_board is not None
            else "Archive contains no schematic sheets; extracted pad-level pinout from PCB layout."
        )
        return build_project_pin_netlist(
            pcb_pins,
            project_name=resolved_name,
            source_kind="pcb_pad_fallback",
            pages=(),
            parse_warnings=warnings,
        )

    warnings.append("No schematic or PCB component pins found in input.")
    return build_project_pin_netlist(
        (),
        project_name=resolved_name,
        source_kind="empty",
        pages=page_titles,
        parse_warnings=warnings,
    )


def extract_schematic_layout_snapshot(
    path: Path | str | bytes,
    *,
    filename: str | None = None,
    project_name: str | None = None,
    schematic_board: str | None = None,
) -> SchematicLayoutSnapshot:
    """Extract per-page schematic layout geometry and pin connectivity into a snapshot."""
    src_obj: Path | bytes
    if isinstance(path, bytes):
        src_obj = path
        resolved_name = project_name or (Path(filename).stem if filename else "schematic")
    else:
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(f"Schematic source path does not exist: {target}")
        if (
            target.is_file()
            and target.suffix.lower() == ".eprj3"
            and not _is_jlc_zip_file(target)
        ):
            target = target.parent
        src_obj = target
        resolved_name = project_name or target.stem

    snapshot = SchematicLayoutSnapshot(name=resolved_name)
    streams = _iter_archive_record_streams(src_obj, filename=filename)
    devices: dict[str, dict[str, str]] = {}
    _parse_jlc_schematic_documents(
        streams, devices, layout_out=snapshot, unique_labels=True,
        schematic_board=schematic_board, infer_single_board=True,
    )
    return snapshot


def diagnose_archive_schematic_absence(path: Path | str | None) -> dict[str, Any]:
    """Inspect a board archive read-only to explain why schematic sheets were not found."""
    if path is None:
        return {
            "ok": False,
            "reason_code": "no_board_archive",
            "reason_zh": "未提供包含原理图的工程文件或宿主实时原理图数据。",
            "archive_doc_types": [],
            "sheet_count": 0,
            "sheet_names": [],
        }
    target = Path(path)
    if not target.exists():
        return {
            "ok": False,
            "reason_code": "board_path_missing",
            "reason_zh": f"工程路径不存在：{target.name}",
            "archive_doc_types": [],
            "sheet_count": 0,
            "sheet_names": [],
        }
    suffix = target.suffix.lower()
    if suffix in {".kicad_pcb", ".kicad_pro"}:
        pro_path = target if suffix == ".kicad_pro" else target.with_suffix(".kicad_pro")
        sch_path = target.with_suffix(".kicad_sch")
        has_pro = pro_path.is_file()
        has_sch = sch_path.is_file()
        doc_types_kicad: list[str] = ["KICAD_PCB"]
        loaded_files: list[str] = []
        if has_pro:
            doc_types_kicad.append("KICAD_PRO")
            loaded_files.append(pro_path.name)
        if has_sch:
            doc_types_kicad.append("KICAD_SCH")
            loaded_files.append(sch_path.name)
        if has_pro and has_sch:
            bundle_mode = "full_project"
            reason_code = "kicad_project_loaded"
            reason_zh = (
                f"已加载 KiCad 工程附属文件（{pro_path.name}、{sch_path.name}），"
                "保留了网络类、设计规则与器件原理图引脚/DNP 属性；"
                "完整多页原理图网表比对当前仅支持嘉立创工程。"
            )
        elif has_sch:
            bundle_mode = "with_schematic"
            reason_code = "kicad_sch_loaded"
            reason_zh = (
                f"已加载 KiCad 原理图文件（{sch_path.name}）用于器件引脚功能与 DNP 识别，"
                "未附带 .kicad_pro 项目规则文件。"
            )
        elif has_pro:
            bundle_mode = "with_project"
            reason_code = "kicad_project_without_sch"
            reason_zh = (
                f"已加载 KiCad 项目规则文件（{pro_path.name}），"
                "但未附带同名 .kicad_sch 原理图文件。"
            )
        else:
            bundle_mode = "pcb_only"
            reason_code = "kicad_pcb_only"
            reason_zh = (
                "当前仅导入独立 KiCad PCB 文件（未附带 .kicad_pro / .kicad_sch），"
                "网络类、设计规则与原理图引脚信息不可用。"
            )
        return {
            "ok": False,
            "reason_code": reason_code,
            "reason_zh": reason_zh,
            "archive_doc_types": doc_types_kicad,
            "sheet_count": 1 if has_sch else 0,
            "sheet_names": [sch_path.name] if has_sch else [],
            "source": "kicad_project_bundle" if loaded_files else None,
            "kicad_sidecars": {
                "project_file": pro_path.name if has_pro else None,
                "schematic_file": sch_path.name if has_sch else None,
                "loaded_files": loaded_files,
                "has_project": has_pro,
                "has_schematic": has_sch,
                "bundle_mode": bundle_mode,
            },
        }
    doc_types: list[str] = []
    seen_types: set[str] = set()
    sheet_count = 0
    with contextlib.suppress(Exception):
        if _is_jlc_zip_file(target):
            from eprjphys.core.vault_crypto import board_zip_source

            with zipfile.ZipFile(board_zip_source(target), "r") as zf:
                for member_name in zf.namelist():
                    low_m = member_name.lower()
                    if low_m.endswith((".epcb2", ".epcb")) and "PCB" not in seen_types:
                        seen_types.add("PCB")
                        doc_types.append("PCB")
                    elif low_m.endswith((".efoo2", ".efoo")) and "FOOTPRINT" not in seen_types:
                        seen_types.add("FOOTPRINT")
                        doc_types.append("FOOTPRINT")
                    elif low_m.endswith((".esym2", ".esym")) and "SYMBOL" not in seen_types:
                        seen_types.add("SYMBOL")
                        doc_types.append("SYMBOL")
                    elif low_m.endswith((".edev2", ".edev")) and "DEVICE" not in seen_types:
                        seen_types.add("DEVICE")
                        doc_types.append("DEVICE")
        for _member, lines in _iter_archive_record_streams(target):
            for raw_line in lines:
                if b'"DOCHEAD"' not in raw_line:
                    continue
                record = parse_record(raw_line, {"DOCHEAD"})
                if record is None or record[2] is None:
                    continue
                dt = str(record[2].get("docType") or "").strip().upper()
                if dt and dt not in seen_types:
                    seen_types.add(dt)
                    doc_types.append(dt)
                if dt in {"SCH_PAGE", "SCHEMATIC"}:
                    sheet_count += 1
    if sheet_count == 0:
        if "PCB" in seen_types:
            return {
                "ok": False,
                "reason_code": "pcb_only_export_without_schematics",
                "reason_zh": (
                    "当前归档仅包含 PCB 版图文档（未包含 SCH_PAGE 原理图图页）。"
                    "在嘉立创 EDA 中处于 PCB 标签页单独导出文档时可能仅含 PCB；"
                    "请确保当前工程内包含关联原理图并在插件连接的工程上下文中运行签核。"
                ),
                "archive_doc_types": doc_types,
                "sheet_count": 0,
                "sheet_names": [],
            }
        return {
            "ok": False,
            "reason_code": "archive_has_no_schematic_sheets",
            "reason_zh": "工程归档中未检测到任何原理图图页（SCH_PAGE）。",
            "archive_doc_types": doc_types,
            "sheet_count": 0,
            "sheet_names": [],
        }
    return {
        "ok": False,
        "reason_code": "schematic_sheets_contain_zero_pins",
        "reason_zh": (
            f"检测到 {sheet_count} 张原理图图页，但未解析出任何有效器件引脚"
            "（可能为空图页或未放置器件符号）。"
        ),
        "archive_doc_types": doc_types,
        "sheet_count": sheet_count,
        "sheet_names": [],
    }


def extract_schematic_snapshot_from_host_payload(
    host_payload: Mapping[str, Any] | None,
    *,
    fallback_path: Path | str | None = None,
    project_name: str | None = None,
    host_diag: Mapping[str, Any] | None = None,
    schematic_board: str | None = None,
) -> tuple[SchematicLayoutSnapshot | None, dict[str, Any]]:
    """Resolve multi-sheet schematic pins from live EasyEDA host harvest or board archive."""
    diag: dict[str, Any] = {}
    if isinstance(host_diag, Mapping):
        diag.update(dict(host_diag))
    if isinstance(host_payload, Mapping) and isinstance(host_payload.get("diag"), Mapping):
        for k, v in host_payload["diag"].items():
            diag.setdefault(k, v)

    attempts: list[dict[str, Any]] = list(diag.get("attempts") or [])
    resolved_proj = (
        project_name
        or (str(host_payload.get("projectName") or "") if isinstance(host_payload, Mapping) else "")
        or "project"
    ).strip() or "project"

    def _finalize_success(
        snap: SchematicLayoutSnapshot, source_tag: str
    ) -> tuple[SchematicLayoutSnapshot, dict[str, Any]]:
        comp_refs = sorted({p.refdes for p in snap.pins if p.refdes}, key=natural_sort_key)
        sheet_names = list(snap.pages) or sorted({p.page_name for p in snap.pins if p.page_name})
        diag.update(
            {
                "ok": True,
                "source": source_tag,
                "sheet_count": max(len(sheet_names), int(diag.get("sheet_count") or 0)),
                "parsed_sheet_names": sheet_names,
                "sheet_names": sheet_names or list(diag.get("sheet_names") or []),
                "pin_count": len(snap.pins),
                "component_count": len(comp_refs),
                "reason_code": "ok",
                "reason_zh": (
                    f"已成功读取 {len(sheet_names) or 1} 张原理图图页"
                    f"（{', '.join(sheet_names[:6]) or resolved_proj}），"
                    f"共 {len(comp_refs)} 个器件、{len(snap.pins)} 个引脚。"
                ),
                "attempts": attempts,
            }
        )
        return snap, diag

    # 1. Host full project/schematic archive base64 (`getProjectFile` / `getSchematicFile`)
    if isinstance(host_payload, Mapping):
        arc_b64 = host_payload.get("archive_base64")
        if isinstance(arc_b64, str) and arc_b64.strip():
            try:
                raw_bytes = base64.b64decode(arc_b64.strip())
                snap_arc = extract_schematic_layout_snapshot(
                    raw_bytes,
                    filename=str(host_payload.get("archive_filename") or "project.epro2"),
                    project_name=resolved_proj,
                    schematic_board=schematic_board,
                )
                attempts.append(
                    {
                        "method": str(host_payload.get("source") or "host_project_archive"),
                        "ok": bool(snap_arc.pins),
                        "sheets": list(snap_arc.pages),
                        "pins": len(snap_arc.pins),
                    }
                )
                if snap_arc.pins:
                    return _finalize_success(
                        snap_arc, str(host_payload.get("source") or "host_project_archive")
                    )
            except Exception as exc:
                attempts.append(
                    {"method": "host_project_archive", "ok": False, "error": str(exc)[:160]}
                )

        # 2. Host multi-sheet raw `.esch2` / `.epru` sources (`sheets_source`)
        sheets_src = host_payload.get("sheets_source")
        if isinstance(sheets_src, list) and sheets_src:
            try:
                src_streams: list[tuple[str, Iterator[bytes]]] = []
                for idx_s, entry in enumerate(sheets_src, 1):
                    if isinstance(entry, Mapping) and isinstance(entry.get("source"), str):
                        raw_sname = str(
                            entry.get("name") or entry.get("title") or f"sheet_{idx_s}"
                        ).strip()
                        sname = (
                            raw_sname
                            if raw_sname.lower().endswith((".esch2", ".esch", ".epru", ".json"))
                            else f"{raw_sname}.esch2"
                        )
                        src_streams.append(
                            (sname, iter(entry["source"].encode("utf-8").splitlines()))
                        )
                if src_streams:
                    snap_sheets = SchematicLayoutSnapshot(name=resolved_proj)
                    _parse_jlc_schematic_documents(
                        src_streams, {}, layout_out=snap_sheets, unique_labels=True,
                        infer_single_board=True,
                        schematic_board=schematic_board,
                    )
                    attempts.append(
                        {
                            "method": "host_sheets_source",
                            "ok": bool(snap_sheets.pins),
                            "sheets": list(snap_sheets.pages),
                            "pins": len(snap_sheets.pins),
                        }
                    )
                    if snap_sheets.pins:
                        return _finalize_success(
                            snap_sheets, str(host_payload.get("source") or "host_sheets_source")
                        )
            except Exception as exc:
                attempts.append(
                    {"method": "host_sheets_source", "ok": False, "error": str(exc)[:160]}
                )

        # 3. Host `eda_netlist` (JSON components, multi-sheet `primitive_pins`, or Protel2 text)
        nl_candidate: Any = host_payload.get("eda_netlist")
        if nl_candidate is None and any(
            k in host_payload for k in ("components", "primitive_pins", "netlist_text")
        ):
            nl_candidate = host_payload
        if nl_candidate is not None:
            try:
                pin_nl = extract_pinout_from_eda_netlist(
                    nl_candidate,
                    project_name=resolved_proj,
                    source_kind=str(host_payload.get("source") or "jlc_eda_netlist"),
                )
                hint_sheets = [
                    str(s).strip()
                    for s in (host_payload.get("sheet_names") or diag.get("sheet_names") or ())
                    if isinstance(s, str) and str(s).strip()
                ]
                snap_nl = _netlist_to_layout_snapshot(pin_nl, fallback_pages=hint_sheets)
                attempts.append(
                    {
                        "method": str(host_payload.get("source") or "host_eda_netlist"),
                        "ok": bool(snap_nl.pins),
                        "sheets": list(snap_nl.pages),
                        "pins": len(snap_nl.pins),
                    }
                )
                if snap_nl.pins:
                    return _finalize_success(
                        snap_nl, str(host_payload.get("source") or "host_eda_netlist")
                    )
            except Exception as exc:
                attempts.append(
                    {"method": "host_eda_netlist", "ok": False, "error": str(exc)[:160]}
                )

    # 4. Fallback to board archive on disk (`board_p`)
    if fallback_path is not None:
        fb_p = Path(fallback_path)
        if fb_p.exists():
            try:
                snap_fb = extract_schematic_layout_snapshot(
                    fb_p, project_name=resolved_proj, schematic_board=schematic_board
                )
                attempts.append(
                    {
                        "method": "board_archive",
                        "ok": bool(snap_fb.pins),
                        "sheets": list(snap_fb.pages),
                        "pins": len(snap_fb.pins),
                    }
                )
                if snap_fb.pins:
                    return _finalize_success(snap_fb, "board_archive")
            except Exception as exc:
                attempts.append({"method": "board_archive", "ok": False, "error": str(exc)[:160]})

    arc_diag = diagnose_archive_schematic_absence(fallback_path)
    reason_code = str(diag.get("reason_code") or arc_diag.get("reason_code") or "no_schematic_pins")
    reason_zh = str(diag.get("reason_zh") or arc_diag.get("reason_zh") or "未读取到原理图引脚。")
    diag.update(
        {
            "ok": False,
            "source": None,
            "pin_count": 0,
            "component_count": 0,
            "archive_doc_types": arc_diag.get("archive_doc_types", []),
            "sheet_count": int(diag.get("sheet_count") or arc_diag.get("sheet_count") or 0),
            "sheet_names": list(diag.get("sheet_names") or arc_diag.get("sheet_names") or []),
            "reason_code": reason_code,
            "reason_zh": reason_zh,
            "attempts": attempts,
        }
    )
    return None, diag


__all__ = [
    "_ELECTRICAL_TYPE_MAP",
    "_LAYOUT_RECORDS_BY_DOCUMENT",
    "_PAGE_LAYOUT_RECORDS",
    "_PAGE_RECORDS",
    "_RECORDS_BY_DOCUMENT",
    "_SNAP_TOLERANCE",
    "_PageComp",
    "_SymbolDef",
    "_SymbolPinDef",
    "_UnionFind",
    "_board_pins",
    "_compute_pcb_parity",
    "board_pins",
    "compute_pcb_parity",
    "_compute_symbol_bbox",
    "_estimate_text_bbox",
    "_extract_device_uuid_from_attrs",
    "_extract_dots_points",
    "_extract_pcb_fallback_pins",
    "_extract_text_scalar",
    "_extract_wire_polylines",
    "_iter_archive_record_streams",
    "_netlist_to_layout_snapshot",
    "_norm_bbox",
    "_normalize_electrical_type",
    "_page_labels",
    "_parse_jlc_schematic_documents",
    "_read_project_index",
    "_rect_record_bbox",
    "_safe_float",
    "_strip_multipart_suffix",
    "_text_of",
    "_transform_local_point",
    "_transform_pin_tip",
    "_wanted_records",
    "diagnose_archive_schematic_absence",
    "classify_pcb_net_mismatches",
    "enrich_component_fields",
    "extract_pinout_from_eda_netlist",
    "extract_project_pinout",
    "extract_schematic_layout_snapshot",
    "extract_schematic_snapshot_from_host_payload",
    "parse_protel2_netlist_pins",
    "with_pcb_parity",
]
