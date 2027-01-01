"""HTTP mixin for inspect, scene, topology, pinout, jobs, analyze, and studies."""

from __future__ import annotations

import base64
import binascii
import contextlib
import contextvars
import hashlib
import inspect
import math
import re
import threading
import uuid
from collections.abc import Mapping
from dataclasses import asdict, replace
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import eprjphys.pipeline as _pipeline
from eprjphys.adapters.jlc_schematic import (
    extract_pinout_from_eda_netlist,
    extract_project_pinout,
)
from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.observability import (
    TimingCollector,
    activate_timing_collector,
    reset_timing_collector,
)
from eprjphys.core.payload import dumps_canonical
from eprjphys.core.performance_mode import PERFORMANCE_MODE_RATIO, performance_budget_scope
from eprjphys.core.pinout import PinRecord, build_project_pin_netlist, slice_pinout
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.telemetry import bucket_count
from eprjphys.core.topology import (
    DEFAULT_DECAP_PROXIMITY_MM,
    extract_board_topology,
    topology_view,
    validate_decap_proximity_mm,
)
from eprjphys.core.vault_crypto import blind_cache_id, current_vault_key, vault_key_fingerprint
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.demo import (
    DEMO_BOARD_FILENAME,
    DEMO_PROJECT_KEY_SEED,
    DEMO_PROJECT_NAME,
    demo_board_bytes,
    demo_intent_text,
)
from eprjphys.orchestration.bridge_common import (
    MAX_SIDECAR_COUNT,
    MAX_SIDECAR_TOTAL_BYTES,
    sanitize_kicad_sidecar_filename,
)
from eprjphys.pipeline import (
    clear_gnd_scan_cache,
    compute_geometry_hash,
    identify_board_gnd_noise,
    run_gnd_noise_scan,
)
from eprjphys.report.summary import translate_bridge_error
from eprjphys.server.jobs import JobRejectedError
from eprjphys.server.ota import is_loopback_host
from eprjphys.server.progressive_jobs import (
    job_stages,
    progressive_tracker_scope,
)
from eprjphys.solvers.gnd_return import (
    GND_SCAN_MAX_DX_MM,
    GND_SCAN_MIN_DX_MM,
    parse_gnd_scan_config,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import validate_worker_timeout_ms
from eprjphys.vcs.lifecycle import workspace_lock_for

from .analysis import (
    _analysis_cache_record,
    _analysis_revision,
    _AnalysisStream,
    _analyze_cached_board_with_headers,
    _cached_gnd_scan,
    _provenance_source,
)
from .cache import CachedBoardEntry
from .common import (
    CACHE_SCHEMA_VERSION,
    DEFAULT_IMPEDANCE_ER,
    DEFAULT_IMPEDANCE_TOL_PCT,
    DEFAULT_IMPEDANCE_TOP_N,
    DEFAULT_MAX_SKEW_PS,
    DEFAULT_SE_TARGET_OHM,
    MAX_TOP_N,
    MIN_TOP_N,
    BoardTokenNotFoundError,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    _parse_bounded_int,
    _parse_finite_float,
    _resolve_performance_mode,
    _sanitize_upload_filename,
    _stamp_performance_metadata,
    _vcs_opt_str,
)
from .context import DomainController
from .findings import _audit_geometry_key, _extract_layout_limit_overrides, _layout_input_hash
from .heatmaps import (
    _impedance_cache_key,
    _scan_board_impedance_cached,
    _serialize_impedance_summary,
)
from .inspect import _inspect_board_bytes, _resolve_cached_rail_inputs
from .studies import _study_board
from .worker_analysis import _analyze_cached_board_via_worker
from .workspace import (
    _export_demo_board_copy,
    _has_managed_history,
    _managed_dirs,
    _remove_managed_workspace,
)

if TYPE_CHECKING:
    from .server import BridgeServer


def _integrity_sweep_config(config, analysis=None):
    """Translate the panel's inclusive point count into pdn_ac's log density."""
    import numpy as np

    if config is not None and not isinstance(config, Mapping):
        raise BridgeValidationError("Expected an integrity config object.")
    cfg = dict(config or {})
    defaults = analysis if isinstance(analysis, Mapping) else {}
    aliases = ("f_min_hz", "f_max_hz", "n_points")
    if not any(k in cfg or k in defaults for k in aliases):
        return config
    # An explicit native range takes precedence over stored UI defaults.
    bounds = cfg.get("frequency_hz", defaults.get("frequency_hz", (100, 1e9)))
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
        raise BridgeValidationError("frequency_hz requires [start, stop] in Hz.")
    lo, hi = bounds
    if "frequency_hz" not in cfg:
        lo = cfg.get("f_min_hz", defaults.get("f_min_hz", lo))
        hi = cfg.get("f_max_hz", defaults.get("f_max_hz", hi))
    lo = _parse_finite_float(lo, "f_min_hz", min_val=0, exclusive_min=True)
    hi = _parse_finite_float(hi, "f_max_hz", min_val=lo, exclusive_min=True, max_val=1e12)
    cfg["frequency_hz"] = [lo, hi]
    count = cfg.get("n_points")
    if count is None and "points_per_decade" not in cfg:
        count = defaults.get("n_points")
    if count is not None:
        if not math.isfinite(hi / lo):
            raise BridgeValidationError("Invalid frequency span.")
        decades = float(np.log10(hi / lo))
        lower, upper = math.ceil(2 * decades) + 1, math.ceil(1000 * decades) + 1
        try:
            n = _parse_bounded_int(count, "n_points", min_val=lower, max_val=upper)
        except BridgeValidationError as exc:
            raise BridgeValidationError(
                str(exc), user_message=f"扫频频点数必须为 {lower} 到 {upper} 之间的整数。"
            ) from exc
        # pdn_ac uses ceil(decades * density) + 1. Avoid an extra point
        # when the round trip through a non-integer decade rounds upward.
        density = min(1000.0, (n - 1) / decades)
        if decades * density > n - 1:
            density = math.nextafter(density, 0.0)
        cfg["points_per_decade"] = max(2.0, density)
    return cfg


class BoardController(DomainController):
    """Domain controller for inspect, scene, topology, pinout, jobs, analyze, and studies."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _handle_inspect(self, body: bytes) -> dict[str, Any]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        header_refresh = (self.headers.get("X-Force-Refresh") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        routing_data: Mapping[str, Any] | None = None
        project_uuid: str | None = None
        raw_doc_uuid = (self.headers.get("X-EprjPhys-Document-Uuid") or "").strip()
        document_uuid: str | None = raw_doc_uuid or None
        project_name: str | None = None
        sidecar_files: list[tuple[str, bytes]] | None = None
        if ctype == "application/json":
            data = self._decode_json_object(body)
            routing_data = data
            sample = data.get("sample")
            if sample is not None:
                if sample != "builtin":
                    raise BridgeValidationError(
                        "Parameter 'sample' only accepts 'builtin'.",
                        error_code="INVALID_FILE",
                    )
                raw_bytes = demo_board_bytes()
                payload = _inspect_board_bytes(
                    self.server.board_cache,
                    raw_bytes,
                    "eprjphys_demo.epro2",
                    force_refresh=bool(data.get("force_refresh", header_refresh)),
                    return_path_cache=self.server.return_path_cache,
                    impedance_cache=self.server.impedance_cache,
                    layout_audit_cache=self.server.layout_audit_cache,
                    project_uuid=DEMO_PROJECT_KEY_SEED,
                    project_name=DEMO_PROJECT_NAME,
                    intent_text=demo_intent_text(),
                )
                payload["sample"] = {
                    "kind": "builtin",
                    "display_name": DEMO_PROJECT_NAME,
                    "export_filename": DEMO_BOARD_FILENAME,
                    "export_path": _export_demo_board_copy(raw_bytes),
                }
                payload["cached_boards"] = len(self.server.board_cache)
                payload["cached_analyses"] = len(self.server.analysis_cache)
                self._send_json(HTTPStatus.OK, payload)
                return payload
            raw_b64 = data.get("content_base64")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                raise BridgeValidationError(
                    "Missing required string field 'content_base64'.",
                    error_code="INVALID_FILE",
                )
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            cleaned_b64 = "".join(raw_b64.split())
            raw_bytes = base64.b64decode(cleaned_b64, validate=True)
            filename = (
                data.get("filename") if "filename" in data else self.headers.get("X-Filename")
            )
            raw_sidecars = data.get("sidecar_files")
            if raw_sidecars is not None:
                if not isinstance(raw_sidecars, list):
                    raise BridgeValidationError(
                        "Field 'sidecar_files' must be a list of {filename, content_base64} objects.",
                        error_code="INVALID_FILE",
                    )
                if len(raw_sidecars) > MAX_SIDECAR_COUNT:
                    raise BridgeValidationError(
                        f"Too many sidecar files ({len(raw_sidecars)} > {MAX_SIDECAR_COUNT}).",
                        error_code="INVALID_FILE",
                    )
                decoded_sidecars: list[tuple[str, bytes]] = []
                total_sidecar_bytes = 0
                for item in raw_sidecars:
                    if not isinstance(item, Mapping):
                        raise BridgeValidationError(
                            "Each item in 'sidecar_files' must be an object with 'filename' and 'content_base64'.",
                            error_code="INVALID_FILE",
                        )
                    sc_name = sanitize_kicad_sidecar_filename(item.get("filename"))
                    sc_b64 = item.get("content_base64")
                    if not isinstance(sc_b64, str):
                        raise BridgeValidationError(
                            f"Sidecar '{sc_name}' is missing string field 'content_base64'.",
                            error_code="INVALID_FILE",
                        )
                    if "," in sc_b64[:80] and sc_b64.lstrip().lower().startswith("data:"):
                        sc_b64 = sc_b64.split(",", 1)[1]
                    try:
                        sc_bytes = base64.b64decode("".join(sc_b64.split()), validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise BridgeValidationError(
                            f"Invalid base64 payload for sidecar '{sc_name}': {exc}",
                            error_code="INVALID_FILE",
                        ) from exc
                    total_sidecar_bytes += len(sc_bytes)
                    if total_sidecar_bytes > MAX_SIDECAR_TOTAL_BYTES:
                        raise BridgeValidationError(
                            f"Total sidecar payload exceeds {MAX_SIDECAR_TOTAL_BYTES}-byte limit.",
                            error_code="INVALID_FILE",
                        )
                    decoded_sidecars.append((sc_name, sc_bytes))
                sidecar_files = decoded_sidecars
            force_refresh = bool(data.get("force_refresh", header_refresh))
            if isinstance(data.get("project_uuid"), str) and data["project_uuid"].strip():
                project_uuid = data["project_uuid"].strip()
            if isinstance(data.get("document_uuid"), str) and data["document_uuid"].strip():
                document_uuid = data["document_uuid"].strip()
            if isinstance(data.get("project_name"), str) and data["project_name"].strip():
                project_name = data["project_name"].strip()
        else:
            raw_bytes = body
            filename = self.headers.get("X-Filename") or "board.epro2"
            force_refresh = header_refresh

        restore_txid_raw = (routing_data or {}).get("restore_transaction_id")
        restore_txid = (
            restore_txid_raw.strip()
            if isinstance(restore_txid_raw, str) and restore_txid_raw.strip()
            else None
        )
        source = (routing_data or {}).get("editor_source")
        if not (document_uuid and project_uuid and isinstance(source, str)
                and source.strip() and is_loopback_host(self.client_address[0])):
            source = None
        with self._maybe_enforce_session_routing(routing_data):
            payload = _inspect_board_bytes(
                self.server.board_cache,
                raw_bytes,
                filename,
                force_refresh=force_refresh,
                defer_baseline=(
                    True
                    if not routing_data or routing_data.get("defer_baseline") is None
                    else bool(routing_data.get("defer_baseline"))
                ),
                return_path_cache=self.server.return_path_cache,
                impedance_cache=self.server.impedance_cache,
                layout_audit_cache=self.server.layout_audit_cache,
                project_uuid=project_uuid,
                document_uuid=document_uuid,
                project_name=project_name,
                restore_transaction_id=restore_txid,
                accepted_copper=(routing_data or {}).get("accepted_copper"),
                editor_text=source,
                sidecar_files=sidecar_files,
            )
        payload["cached_boards"] = len(self.server.board_cache)
        payload["cached_analyses"] = len(self.server.analysis_cache)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_board_scene_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        board_token = (query.get("board_token", [None])[0] or "").strip()
        if not board_token:
            raise BridgeValidationError("Missing required query parameter 'board_token'.")
        entry = self.server.board_cache.get(board_token)
        if entry is None:
            raise BoardTokenNotFoundError(
                f"Unknown or expired board_token: {board_token}. Call /api/v1/inspect first."
            )
        body, gzip_encoded = entry.pcb_scene_bytes(
            enveloped=self._wants_envelope_response(),
            gzip_encoded=self._accepts_gzip(),
        )
        self._send_json_bytes(HTTPStatus.OK, body, gzip_encoded=gzip_encoded)
        return {"ok": True, "board_token_prefix": entry.board_token[:12]}

    def _handle_topology_extract(self, body: bytes) -> tuple[dict[str, int], bool]:
        from eprjphys.adapters.topology import (
            merge_device_attributes,
            topology_sources,
            uploaded_sources,
        )
        from eprjphys.report.topology_report import (
            render_topology_csv,
            render_topology_markdown,
            render_topology_sealed_json,
        )

        data = self._decode_json_object(body)
        for key in ("board_token", "content_base64", "project_name", "filename", "domain",
                    "from_ref", "to_ref", "net_filter", "export_format"):
            if key in data and not isinstance(data[key], str):
                raise BridgeValidationError(f"Parameter '{key}' must be a string.")
        for key in ("include_power_in_query", "pass_series", "query_only"):
            if key in data and not isinstance(data[key], bool):
                raise BridgeValidationError(f"Parameter '{key}' must be a boolean.")
        try:
            radius = validate_decap_proximity_mm(
                data.get("decap_proximity_mm", DEFAULT_DECAP_PROXIMITY_MM)
            )
        except ValueError as exc:
            raise BridgeValidationError(
                str(exc),
                user_title="去耦邻近半径无效",
                user_message="请填写 0.5 至 100 mm 的数值。",
            ) from exc
        hops = _parse_bounded_int(data.get("max_hops", 6), "max_hops", min_val=1, max_val=8)
        limit = _parse_bounded_int(data.get("limit", 20), "limit", min_val=1, max_val=200)
        token = data.get("board_token", "").strip()
        entry = self.server.board_cache.get(token) if token else None
        if token and entry is None:
            raise BoardTokenNotFoundError("Expired board_token. Call /api/v1/inspect first.")
        raw = None
        filename = entry.filename if entry else data.get("filename", "board.epro2")
        project = data.get("project_name") or (entry and entry.project_name) or Path(filename).stem
        board = entry.board if entry else None
        intent = entry.intent if entry else None
        if not entry and data.get("content_base64"):
            encoded = data["content_base64"].strip()
            if encoded.startswith("data:"):
                encoded = encoded.partition(",")[2]
            raw = base64.b64decode("".join(encoded.split()), validate=True)
            if Path(filename).suffix.lower() not in {".esch2", ".json", ".eprj3"}:
                filename = _sanitize_upload_filename(filename)
        live = data.get("eda_netlist")
        if live is not None and not isinstance(live, (Mapping, str)):
            raise BridgeValidationError("Expected an EDA netlist object or JSON string.")
        pins = None
        if live:
            pins = (
                entry.live_pins(project, live)
                if entry
                else extract_pinout_from_eda_netlist(live, project_name=project)
            )
        if pins and not pins.components:
            pins = None
        if not (entry or raw or pins):
            raise BridgeValidationError("Provide board_token, content_base64 or eda_netlist.")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        # A token covers the original archive bytes. Live netlists and changed intent
        # invalidate the snapshot independently, without reparsing the PCB on each query.
        key = (
            vault_key_fingerprint(),
            token or hashlib.sha256(raw or b"").hexdigest(),
            filename,
            project,
            pins.content_hash if pins else "archive",
            str(radius),
            hashlib.sha256(repr(intent).encode()).hexdigest(),
        )
        cache = self.server.topology_cache
        with self.server.topology_lock:
            snapshot = cache.get(key)
            if snapshot:
                cache.move_to_end(key)
        hit = snapshot is not None
        with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
            if snapshot is None:
                if raw:
                    archive, board = uploaded_sources(raw, filename)
                    pins = merge_device_attributes(pins, archive)
                    if board is not None:
                        self._resolve_performance_mode(data, board)
                if entry:
                    if (
                        Path(filename).suffix.lower()
                        in {".epro2", ".eprj3", ".zip", ".epru", ".epcb2"}
                        and (entry._sealed_raw is not None or entry.managed_board_path)
                    ):
                        if entry._sealed_raw is not None:
                            archive, board = uploaded_sources(
                                entry.raw_bytes, filename, document_uuid=entry.document_uuid,
                                cached_board=board,
                            )
                        else:
                            archive, board = topology_sources(
                                Path(entry.managed_board_path), document_uuid=entry.document_uuid,
                                cached_board=board,
                            )
                        archive = replace(archive, project_name=project)
                    else:
                        archive = entry.archive_pins(project)
                    pins = merge_device_attributes(pins, archive)
                if not pins or not pins.components:
                    raise BridgeValidationError("No component pins in this project.")
                snapshot = extract_board_topology(pins, board, intent, decap_proximity_mm=radius)
                with self.server.topology_lock:
                    cache[key] = snapshot
                    if len(cache) > 8:
                        cache.popitem(last=False)

            topo = topology_view(
                snapshot, domain=data.get("domain", "all"), from_ref=data.get("from_ref", ""),
                to_ref=data.get("to_ref", ""), net_filter=data.get("net_filter", ""),
                max_hops=hops, limit=limit, pass_series=data.get("pass_series", True),
                include_power_in_query=data.get("include_power_in_query", False),
            )
            fmt = data.get("export_format")
            if fmt:
                renderers = {"md": render_topology_markdown, "csv": render_topology_csv,
                             "json": render_topology_sealed_json}
                if fmt not in renderers:
                    raise BridgeValidationError("Unsupported export format.")
                result = {"report": renderers[fmt](topo, surface="ext_ui")}
            elif data.get("query_only"):
                result = {
                    "query_paths": [asdict(p) for p in topo.query_paths],
                    "content_hash": topo.content_hash,
                    "decap_proximity_mm": topo.decap_proximity_mm,
                }
            else:
                result = topo.to_canonical_dict()
        resp_payload: dict[str, Any] = {"ok": True, "cache_hit": hit, **result}
        _stamp_performance_metadata(resp_payload, perf_budget)
        self._send_json(HTTPStatus.OK, resp_payload)
        return topo.summary, hit

    def _handle_pinout_extract(
        self,
        body: bytes,
        query: dict[str, list[str]],
    ) -> dict[str, Any]:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        data: dict[str, Any] = {}
        raw_binary: bytes | None = None
        if ctype == "application/json":
            data = self._decode_json_object(body)
        elif body:
            raw_binary = body
            # Allow query-string slicing overrides for raw binary uploads
            for key in ("filename", "project_name", "net_class", "format"):
                val = query.get(key, [None])[0]
                if val is not None:
                    data[key] = val
            for key in ("designators", "nets", "pages"):
                val = query.get(key, [None])[0]
                if val is not None:
                    data[key] = [item.strip() for item in val.split(",") if item.strip()]
            if "offset" in query:
                data["offset"] = int(query["offset"][0])
            if "limit" in query:
                data["limit"] = int(query["limit"][0])
        else:
            raise BridgeValidationError(
                "Missing request body for /api/v1/pinout/extract.",
                error_code="INVALID_PARAM",
            )

        def _parse_str_seq(raw_val: Any, field_name: str) -> list[str] | None:
            if raw_val is None:
                return None
            if isinstance(raw_val, str):
                items = [s.strip() for s in raw_val.split(",") if s.strip()]
                return items or None
            if isinstance(raw_val, list):
                out: list[str] = []
                for item in raw_val:
                    if not isinstance(item, str):
                        raise BridgeValidationError(
                            f"Each item in '{field_name}' must be a string."
                        )
                    cleaned = item.strip()
                    if cleaned:
                        out.append(cleaned)
                return out or None
            raise BridgeValidationError(
                f"Parameter '{field_name}' must be a list of strings or comma-separated string."
            )

        project_name_raw = data.get("project_name")
        project_name = (
            project_name_raw.strip()
            if isinstance(project_name_raw, str) and project_name_raw.strip()
            else None
        )
        filename_raw = (
            data.get("filename") if "filename" in data else self.headers.get("X-Filename")
        )
        filename = (
            filename_raw.strip() if isinstance(filename_raw, str) and filename_raw.strip() else None
        )
        include_pcb_parity = bool(data.get("include_pcb_parity", True))
        include_unconnected = bool(data.get("include_unconnected", True))
        include_csv_full = bool(data.get("include_csv_full", False))

        designators = _parse_str_seq(data.get("designators"), "designators")
        nets = _parse_str_seq(data.get("nets"), "nets")
        pages = _parse_str_seq(data.get("pages"), "pages")
        net_class_raw = data.get("net_class")
        if net_class_raw is not None and not isinstance(net_class_raw, str):
            raise BridgeValidationError("Parameter 'net_class' must be a string.")
        net_class = (
            net_class_raw.strip()
            if isinstance(net_class_raw, str) and net_class_raw.strip()
            else None
        )
        fmt_raw = str(data.get("format") or "compact_json").strip().lower()
        fmt_val = "csv" if fmt_raw == "csv" else "compact_json"
        offset = (
            _parse_bounded_int(data["offset"], "offset", min_val=0, max_val=1_000_000)
            if data.get("offset") is not None
            else 0
        )
        limit = (
            _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=2000)
            if data.get("limit") is not None
            else 200
        )

        eda_netlist = data.get("eda_netlist")
        board_token_raw = data.get("board_token")
        content_b64 = data.get("content_base64")

        if eda_netlist is not None:
            if not isinstance(eda_netlist, (Mapping, str)):
                raise BridgeValidationError(
                    "Parameter 'eda_netlist' must be a JSON object or JSON string."
                )
            entry = (
                self.server.board_cache.get(board_token_raw.strip())
                if isinstance(board_token_raw, str) and board_token_raw.strip()
                else None
            )
            if entry:
                project = project_name or entry.project_name or Path(entry.filename).stem
                netlist = entry.live_pins(project, eda_netlist)
            else:
                netlist = extract_pinout_from_eda_netlist(
                    eda_netlist,
                    project_name=project_name or (Path(filename).stem if filename else "project"),
                )
        elif isinstance(board_token_raw, str) and board_token_raw.strip():
            tok = board_token_raw.strip()
            entry = self.server.board_cache.get(tok)
            if entry is None:
                raise BoardTokenNotFoundError(
                    f"Unknown or expired board_token: {tok}. Call /api/v1/inspect first."
                )
            resolved_proj = (
                project_name
                or entry.project_name
                or (Path(entry.filename).stem if entry.filename else "project")
            )
            if entry._sealed_raw is not None:
                netlist = entry.archive_pins(resolved_proj, parity=include_pcb_parity)
            elif entry.managed_board_path and Path(entry.managed_board_path).is_file():
                netlist = extract_project_pinout(
                    Path(entry.managed_board_path),
                    board=entry.board,
                    filename=entry.filename,
                    project_name=resolved_proj,
                    include_pcb_parity=include_pcb_parity,
                )
            else:
                comp_lookup = {c.refdes: c for c in entry.board.components}
                pad_pins: list[PinRecord] = []
                for pad in entry.board.pads:
                    if not pad.refdes or not pad.pin:
                        continue
                    comp = comp_lookup.get(pad.refdes)
                    pad_pins.append(
                        PinRecord(
                            designator=pad.refdes,
                            pin_number=pad.pin,
                            net=pad.net or "",
                            footprint=comp.footprint if comp else "",
                            value=comp.value if comp else "",
                        )
                    )
                netlist = build_project_pin_netlist(
                    pad_pins,
                    project_name=resolved_proj,
                    source_kind="pcb_pad_fallback",
                )
        elif isinstance(content_b64, str) and content_b64.strip():
            raw_b64 = content_b64
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            cleaned_b64 = "".join(raw_b64.split())
            try:
                decoded = base64.b64decode(cleaned_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise BridgeValidationError(
                    f"Invalid base64 payload in 'content_base64': {exc}",
                    error_code="INVALID_FILE",
                ) from exc
            netlist = extract_project_pinout(
                decoded,
                filename=filename or "board.epro2",
                project_name=project_name,
                include_pcb_parity=include_pcb_parity,
            )
        elif raw_binary is not None:
            netlist = extract_project_pinout(
                raw_binary,
                filename=filename or "board.epro2",
                project_name=project_name,
                include_pcb_parity=include_pcb_parity,
            )
        else:
            raise BridgeValidationError(
                "Provide one of 'eda_netlist', 'board_token', 'content_base64', or raw binary body."
            )

        sliced = slice_pinout(
            netlist,
            designators=designators,
            nets=nets,
            net_class=net_class,
            pages=pages,
            offset=offset,
            limit=limit,
            fmt=fmt_val,
            include_unconnected=include_unconnected,
        )
        payload: dict[str, Any] = {"ok": True, **sliced}
        if include_csv_full:
            payload["csv_full"] = netlist.to_csv()
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _start_progressive(self, kind, stages, compute):
        """Run a request in its own vault/budget context, not on the response socket."""
        server = self.server
        registry = server.progressive_jobs
        job = registry.create_job(kind, vault_key_fingerprint(), stages, threading.Event())
        job.owner = self._request_session_id()
        initial = job.tracker.snapshot_progress()
        initial["state"] = "running"
        labels = {
            "analyze": "物理分析",
            "scan-rails": "扫描电源轨",
            "gnd-return/scan": "扫描地回流",
            "stitch/coverage": "缝合覆盖检查",
            "stitch/plan": "规划缝合孔",
            "stitch/evaluate": "评估缝合方案",
            "gate/padcheck": "焊盘检查",
            "gate/dfm": "可制造性检查",
        }

        def execute():
            with job.lock:
                job.check()
                job.status = "running"
            with progressive_tracker_scope(job.tracker):
                final_meta = compute(job)
                registry.finish(job.job_id, final_meta, immutable=True)

        def run():
            # The POST collector is finalized as soon as the acknowledgement goes out.
            collector = TimingCollector(request_id=uuid.uuid4().hex, path=f"JOB {kind}")
            token = activate_timing_collector(collector)
            try:
                with server.track_active_request():
                    server.scheduler.run(
                        job.owner,
                        stages[-1].label_zh if kind.startswith("study/") else labels[kind],
                        execute,
                        "normal" if kind.startswith("study/") or kind in (
                            "scan-rails", "gnd-return/scan"
                        ) else "interactive",
                        job_id=job.scheduler_id,
                        cancel_event=job.cancel_event,
                    )
            except Exception as exc:
                # A cancelled task can unwind after its terminal entry has expired.
                with contextlib.suppress(KeyError):
                    if job.cancel_event.is_set() or str(exc) == "CANCELLED":
                        registry.cancel(job.job_id, job.vault)
                    else:
                        code = getattr(exc, "error_code", None)
                        if isinstance(exc, JobRejectedError):
                            code = str(exc)
                        elif isinstance(exc, BoardTokenNotFoundError):
                            code = "BOARD_TOKEN_NOT_FOUND"
                        # Keep synchronous error details and the runner's nested error.code.
                        error = translate_bridge_error(
                            exc, error_code=code, user_message=getattr(exc, "user_message", None)
                        )
                        error["code"] = error["error_code"]
                        registry.fail(job.job_id, error, immutable=True)
            finally:
                reset_timing_collector(token)

        context = contextvars.copy_context()
        thread = threading.Thread(
            target=context.run, args=(run,), daemon=True, name=f"progressive-{kind}"
        )
        try:
            thread.start()
        except RuntimeError:
            registry.fail(job.job_id, {"error_code": "THREAD_START_FAILED"})
            raise
        payload = dict(
            ok=True,
            progressive_job=True,
            job_id=job.job_id,
            kind=kind,
            status="running",
            seq=0,
            progress=initial,
        )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_job_progress(self, job_id, *, since_seq="0", cancel=False):
        if not isinstance(job_id, str) or not job_id.strip():
            raise BridgeValidationError("Missing job_id.")
        if not re.fullmatch(r"[0-9]{1,19}", since_seq):
            raise BridgeValidationError("Invalid since_seq.")
        registry = self.server.progressive_jobs
        try:
            if cancel:
                job = registry.cancel(job_id, vault_key_fingerprint())
                if job.status == "cancelled":
                    self.server.scheduler.cancel(job.owner, job.scheduler_id)
                payload = {"ok": True, "job_id": job_id, "status": job.status}
            else:
                payload = registry.poll(
                    job_id, vault_key_fingerprint(), int(since_seq), copy_payload=False
                )
        except KeyError:
            self._send_json(404, {"ok": False, "error_code": "JOB_NOT_FOUND"})
            return {"ok": False}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "status": payload["status"]}

    def _analysis_stage_hits(self, entry, data, dx_mm, budget):
        hits = set()
        cap = max(500_000, budget.max_grid_cells) if budget else 500_000
        if entry.has_discretization(dx_mm, cap, preset=entry.intent.stackup_preset):
            hits.add("grid_roles")
        if data.get("force_refresh") or data.get("skip_board_audits"):
            return hits
        geometry = entry.geometry_hash
        audit_key = _audit_geometry_key(geometry, entry.intent)
        rp_key = f"{audit_key}:perf" if budget else audit_key
        if self.server.return_path_cache.has(rp_key):
            hits.add("return_path")
        rules = data.get("rule_overrides") or {}
        if isinstance(rules, Mapping):
            imp_options = {
                k: rules[k]
                for k in (
                    "default_er", "se_target_ohm", "dp_target_ohm", "dp_override_protocol",
                    "tolerance_pct", "max_skew_ps", "include_soldermask", "detect_cpwg",
                )
                if rules.get(k) is not None
            }
            if self.server.impedance_cache.has(_impedance_cache_key(audit_key, **imp_options)):
                hits.add("impedance")
        board = entry.board
        if entry.intent.stackup_preset:
            board = apply_stackup_preset(board, entry.intent.stackup_preset)
        limits = _extract_layout_limit_overrides(data) or {}
        if self.server.layout_audit_cache.has(
            geometry,
            _layout_input_hash(board, entry.intent),
            canonical_json_fingerprint(limits),
        ):
            hits.add("layout_audit")
        return hits

    def _handle_analyze(self, body: bytes) -> dict[str, Any]:
        if not body:
            raise BridgeValidationError("Missing JSON request body for /api/v1/analyze.")
        data = self._decode_json_object(body)
        use_worker = bool(data.get("use_worker", self.server.enable_worker_isolation))
        coalesce = bool(data.get("coalesce", False))
        use_cache = bool(data.get("use_cache", False))
        cached_board = self.server.board_cache.get(str(data.get("board_token", "")))
        if use_worker and "use_worker" not in data:
            requires_local_geometry = (
                bool(data.get("include_loop_gnd"))
                or bool(data.get("roi_zoom"))
                or bool(data.get("calibrate_vias"))
                or str(data.get("roi_bc_mode") or "flux_matched").strip() != "flux_matched"
                or data.get("port_radius_mm") is not None
                or data.get("roi_dx_mm") is not None
            )
            use_worker = not (
                requires_local_geometry
                or (
                    data.get("coupled")
                    and (
                        data.get("device_thermal_overrides") is not None
                        or data.get("devices") is not None
                        or data.get("thermal_env") is not None
                        or data.get("convection") is not None
                        or data.get("airflow_m_per_s") is not None
                        or (
                            cached_board is not None
                            and cached_board.intent.thermal_env is not None
                        )
                    )
                )
            )
        try:
            dx_for_gate = float(data.get("dx_mm", 0.5))
            if not math.isfinite(dx_for_gate) or dx_for_gate <= 0.0:
                dx_for_gate = 0.5
        except (TypeError, ValueError):
            dx_for_gate = 0.5
        perf_enabled, perf_ratio = self._resolve_performance_mode(
            data,
            cached_board.board if cached_board is not None else None,
            dx_mm=dx_for_gate,
        )

        def _run_analysis(
            *,
            probe=False,
            stream=None,
            worker_preview=False,
            prepared_board=None,
            precomputed_safe_current=None,
        ):
            if use_worker and not probe:
                worker_data = (
                    {**data, "coupled": False, "skip_board_audits": True}
                    if worker_preview
                    else data
                )
                return (
                    _analyze_cached_board_via_worker(
                        self.server.board_cache,
                        worker_data,
                        solver_runner=self.server.solver_runner,
                        return_path_cache=self.server.return_path_cache,
                        impedance_cache=self.server.impedance_cache,
                        layout_audit_cache=self.server.layout_audit_cache,
                        prepared_board=prepared_board,
                        precomputed_safe_current=precomputed_safe_current,
                    ),
                    {},
                )
            result, headers = _analyze_cached_board_with_headers(
                self.server.board_cache,
                data,
                analysis_cache=None if use_worker else self.server.analysis_cache,
                probe_only=probe,
                stream=stream,
                return_path_cache=self.server.return_path_cache,
                impedance_cache=self.server.impedance_cache,
                layout_audit_cache=self.server.layout_audit_cache,
                solve_semaphore=self.server.solve_semaphore,
                key_lock_getter=self.server.get_key_lock,
                seal=False,
            )
            # A requested, open return is different from a loop that was never solved.
            # Preserve its explicit null in the wire summary without changing cached results.
            loop = result.get("loop_ir")
            summary = result.get("summary")
            if (
                isinstance(loop, dict)
                and loop.get("gnd_return_open") is True
                and "loop_drop_mv" in loop
                and loop["loop_drop_mv"] is None
                and isinstance(summary, dict)
                and "loop_drop_mv" not in summary
            ):
                result = {**result, "summary": {**summary, "loop_drop_mv": None}}
            return result, headers

        coord_key: str | None = None
        if coalesce or use_cache:
            key_spec = {
                k: v
                for k, v in data.items()
                if k not in {"coalesce", "use_cache", "target_client_id", "target_document_uuid"}
            }
            key_spec["use_worker"] = use_worker
            key_spec["performance_mode"] = perf_enabled
            if cached_board is not None:
                key_spec["resolved_intent"] = cached_board.intent.to_compact_dict()
                key_spec["layout_v1"] = _layout_input_hash(cached_board.board, cached_board.intent)
            coord_key = f"analyze:{vault_key_fingerprint()}:{canonical_json_fingerprint(key_spec)}"

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            progressive = data.get("progressive") is True
            if use_worker and data.get("worker_timeout_ms") is not None:
                validate_worker_timeout_ms(data["worker_timeout_ms"], **(
                    {"max_timeout_ms": perf_budget.worker_timeout_ms} if perf_budget else {}
                ))
            # Resolve completed results before taking a queue slot or solve permit.
            payload, timing_headers = {}, {}
            if progressive or (not use_worker and not data.get("force_refresh")):
                payload, timing_headers = _run_analysis(probe=True)
            if progressive:
                entry = self._require_cached_entry(data.get("board_token"))
                if use_worker:
                    # Isolated workers return a different, already sliced schema.
                    # Never supply a worker response from a non-isolated solve.
                    worker_inputs = {
                        "isolated": CACHE_SCHEMA_VERSION,
                        "geometry_hash": entry.geometry_hash,
                        "intent": entry.intent,
                        "draft": entry.draft_intent,
                        "extras": entry.extra_rail_fields,
                        "grid_limit": perf_budget.max_grid_cells if perf_budget else None,
                        "request": {
                            k: v
                            for k, v in data.items()
                            if k
                            not in {
                                "force_refresh",
                                "coalesce",
                                "use_cache",
                                "worker_timeout_ms",
                                "target_client_id",
                                "target_document_uuid",
                            }
                        },
                    }
                    worker_key = hashlib.sha256(dumps_canonical(worker_inputs).encode()).hexdigest()
                    if not data.get("force_refresh"):
                        hit, source = self.server.analysis_cache.get(worker_key)
                        if hit is not None:
                            payload = dict(hit["payload"])
                            payload["cache"] = dict(
                                hit=True, source=source, cache_key=worker_key[:16]
                            )
                            payload["summary"] = dict(payload["summary"], cache_hit=True)
                            payload["provenance"] = dict(
                                payload["provenance"],
                                source=_provenance_source(source),
                                revision=_analysis_revision(data),
                            )
                if not payload:
                    prog_top_n = _parse_bounded_int(
                        data.get("top_n", 10),
                        "top_n",
                        min_val=MIN_TOP_N,
                        max_val=MAX_TOP_N,
                    )
                    stages = job_stages(
                        "analyze",
                        entry.board,
                        dx_mm=dx_for_gate,
                        budget=perf_budget,
                        cache_hits=self._analysis_stage_hits(entry, data, dx_for_gate, perf_budget),
                        coupled=bool(data.get("coupled")),
                        include_loop_gnd=bool(data.get("include_loop_gnd")),
                        roi_zoom=bool(data.get("roi_zoom"))
                        or str(data.get("roi_bc_mode")).strip() == "schur",
                        skip_return_path=bool(data.get("skip_return_path")),
                        skip_board_audits=bool(data.get("skip_board_audits")),
                    )

                    def _compute(job):
                        stream = _AnalysisStream(job, prog_top_n, entry=entry)
                        if use_worker:
                            from eprjphys.solvers.plugin_contract import board_geometry_to_dict
                            from eprjphys.solvers.worker_frame import PreparedBoard

                            # Never silently downgrade an isolated solve to in-process.
                            with self.server.solve_semaphore:
                                stream.begin("grid_roles")
                                eff_board = entry.board
                                if entry.intent.stackup_preset:
                                    eff_board = apply_stackup_preset(
                                        eff_board, entry.intent.stackup_preset
                                    )
                                shared_prepared = PreparedBoard(board_geometry_to_dict(eff_board))
                                cached_env = None
                                if data.get("coupled"):
                                    cold, _ = _run_analysis(
                                        worker_preview=True,
                                        prepared_board=shared_prepared,
                                    )
                                    cached_env = cold.get("summary", {}).get(
                                        "safe_current_envelope"
                                    )
                                    # Only the preview suppressed board audits. A
                                    # shallow summary merge cannot later delete keys.
                                    if not data.get("skip_board_audits"):
                                        cold["summary"].pop("board_audits_deferred", None)
                                    for name in (
                                        "grid_roles",
                                        "dc_ir_vias",
                                        "safe_current_envelope",
                                    ):
                                        stream.publish(name, cold)
                                    stream.begin("thermal_coupled")
                                result, _ = _run_analysis(
                                    prepared_board=shared_prepared,
                                    precomputed_safe_current=cached_env,
                                )
                            job.check()
                            self.server.analysis_cache.put(
                                worker_key,
                                _analysis_cache_record(
                                    entry, worker_key, dict(result), result["summary"]["elapsed_ms"]
                                ),
                            )
                        else:
                            result, _ = _run_analysis(stream=stream)
                        result = dict(result)
                        result["cached_boards"] = len(self.server.board_cache)
                        result["cached_analyses"] = len(self.server.analysis_cache)
                        _stamp_performance_metadata(result, perf_budget)
                        return stream.finish(self._seal_power_result(result))

                    return self._start_progressive("analyze", stages, _compute)
                payload = dict(payload)
                payload["status"] = "done"
            elif not payload:
                payload, timing_headers = self.server.scheduler.run(
                    self._request_session_id(),
                    "物理分析",
                    lambda: self.server.coordinator.execute(
                        coord_key,
                        _run_analysis,
                        # The main solver already has a TTL-aware result cache. Replaying
                        # whole HTTP responses would reset the TTL and stale their source.
                        use_cache=use_worker and use_cache and not data.get("force_refresh", False),
                        ttl_ms=int(min(self.server.cache_ttl_seconds, 1e12) * 1000),
                    ),
                    "interactive",
                    coord_key
                    or blind_cache_id(current_vault_key(), hashlib.sha256(body).hexdigest()),
                )
        payload = dict(payload)
        payload["cached_boards"] = len(self.server.board_cache)
        payload["cached_analyses"] = len(self.server.analysis_cache)
        _stamp_performance_metadata(payload, perf_budget)
        payload = self._seal_power_result(payload)
        self._send_json(HTTPStatus.OK, payload, extra_headers=timing_headers or None)
        return payload

    def _seal_power_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        return maybe_seal_structured_dict(
            payload,
            surface="ext_ui",
            build_stamp=self.server.build_info.get("build_stamp", ""),
        )

    def _solver_cache_options(self, fn, *, clear=False, force_refresh=False) -> dict[str, Any]:
        """Forward only supported keywords; a solver TypeError is not a signature probe."""
        options = {"cache_dir": self.server.cache_dir}
        if not clear:
            options["ttl_seconds"] = self.server.cache_ttl_seconds
            options["force_refresh"] = force_refresh
        parameters = inspect.signature(fn).parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
            return options
        return {k: v for k, v in options.items() if k in parameters}

    def _handle_cache_clear(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)

        board_token = data.get("board_token")
        geometry_hash = data.get("geometry_hash")
        clear_boards = bool(data.get("clear_boards", False))

        if board_token is not None and not isinstance(board_token, str):
            raise BridgeValidationError("Parameter 'board_token' must be a string.")
        if geometry_hash is not None and not isinstance(geometry_hash, str):
            raise BridgeValidationError("Parameter 'geometry_hash' must be a string.")

        tok_clean = (
            board_token.strip() if isinstance(board_token, str) and board_token.strip() else None
        )
        gh_clean = (
            geometry_hash.strip()
            if isinstance(geometry_hash, str) and geometry_hash.strip()
            else None
        )

        if (
            data.get("clear_workspaces") is True
            and not tok_clean
            and (board_token is not None or geometry_hash is not None)
        ):
            raise BridgeValidationError("Workspace removal requires board_token or no filter")
        entry = self.server.board_cache.get(tok_clean) if tok_clean else None
        if gh_clean is None and entry is not None and entry.geometry_hash:
            gh_clean = entry.geometry_hash

        if tok_clean or not gh_clean:
            self.server.result_pages.clear(vault_key_fingerprint(), tok_clean)
        if tok_clean is None and gh_clean is None:
            owner_fp = vault_key_fingerprint()
            with self.server._gnd_frame_cache_lock:
                for scan_id in [
                    sid
                    for sid, entry_meta in self.server._gnd_frame_cache.items()
                    if entry_meta.get("vault") == owner_fp
                ]:
                    self.server._gnd_frame_cache.pop(scan_id, None)
        with self.server.topology_lock:
            for key in list(self.server.topology_cache):
                if key[0] == vault_key_fingerprint() and (not tok_clean or key[1] == tok_clean):
                    del self.server.topology_cache[key]
        cleared_workspaces = 0
        preserved_workspaces = 0
        if data.get("clear_workspaces") is True:
            for path, owner in _managed_dirs():
                if owner == vault_key_fingerprint() and (
                    not tok_clean or (entry and str(path) == entry.managed_workspace_root)
                ):
                    with workspace_lock_for(path):
                        if not path.is_dir():
                            continue
                        if _has_managed_history(path):
                            preserved_workspaces += 1
                            continue
                        _remove_managed_workspace(path)
                        cleared_workspaces += 1
        self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
        cleared_analyses = self.server.analysis_cache.clear(
            geometry_hash=gh_clean,
            board_token=tok_clean,
        )
        if tok_clean is None and gh_clean is None:
            cleared_rp = self.server.return_path_cache.clear()
            cleared_imp = self.server.impedance_cache.clear()
            cleared_layout = self.server.layout_audit_cache.clear()
        elif gh_clean is not None:
            cleared_rp = self.server.return_path_cache.clear(gh_clean)
            cleared_imp = self.server.impedance_cache.clear(gh_clean)
            cleared_layout = self.server.layout_audit_cache.clear(gh_clean)
        else:
            cleared_rp = 0
            cleared_imp = 0
            # An unknown token must not evict unrelated boards.
            cleared_layout = 0

        cleared_boards = 0
        if clear_boards:
            cleared_boards = self.server.board_cache.clear(
                board_token=tok_clean,
                geometry_hash=gh_clean,
            )
        else:
            # Never hold the global board lock while waiting on a running preview.
            matching = []
            with self.server.board_cache._lock:
                for b_entry in self.server.board_cache._entries.values():
                    if b_entry.vault_fingerprint != vault_key_fingerprint():
                        continue
                    if tok_clean is not None and b_entry.board_token != tok_clean:
                        continue
                    if gh_clean is not None and b_entry.geometry_hash != gh_clean:
                        continue
                    matching.append(b_entry)
            for b_entry in matching:
                b_entry.clear_operators()
        if gh_clean is not None or tok_clean is None:
            import eprjphys.server.board_studies as board_studies

            clear_gnd_scan_cache(
                gh_clean, **self._solver_cache_options(clear_gnd_scan_cache, clear=True)
            )
            clear_studies = getattr(board_studies, "clear_board_study_cache", None)
            if clear_studies is not None:
                clear_studies(gh_clean, **self._solver_cache_options(clear_studies, clear=True))
        if tok_clean is None and gh_clean is None or clear_boards:
            from eprjphys.server.thermal_study import clear_thermal_study_cache

            clear_thermal_study_cache()

        payload = {
            "ok": True,
            "cleared_analyses": cleared_analyses,
            "cleared_workspaces": cleared_workspaces,
            "preserved_workspaces": preserved_workspaces,
            "cleared_boards": cleared_boards,
            "cleared_return_paths": cleared_rp,
            "cleared_impedance": cleared_imp,
            "cleared_layout_audits": cleared_layout,
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
        }
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _send_large_project_confirm_required(
        self, exc: LargeProjectConfirmRequiredError
    ) -> None:
        self._send_json(
            HTTPStatus.CONFLICT,
            {
                "ok": False,
                "error_code": "LARGE_PROJECT_CONFIRM_REQUIRED",
                "user_title": "大型工程需二次确认",
                "user_message": "当前为大型工程，请确认开启性能模式或暂缓求解。",
                "large_project": exc.large_project,
                "host_perf_profile": exc.host_perf_profile,
            },
        )

    def _resolve_performance_mode(
        self,
        data: Mapping[str, Any],
        board: BoardGeometry | None = None,
        *,
        dx_mm: float = 0.5,
    ) -> tuple[bool, float]:
        return _resolve_performance_mode(data, board, dx_mm=dx_mm)

    def _require_cached_entry(
        self, token_raw: Any, *, field_name: str = "board_token"
    ) -> CachedBoardEntry:
        if token_raw is not None and not isinstance(token_raw, str):
            raise BridgeValidationError(f"Parameter '{field_name}' must be a string.")
        token = (token_raw or "").strip()
        if not token:
            raise BridgeValidationError(f"Missing required field '{field_name}'.")
        entry = self.server.board_cache.get(token)
        if entry is None:
            raise BoardTokenNotFoundError(
                f"Unknown or evicted {field_name} '{token}'. Re-run /api/v1/inspect."
            )
        return entry

    def _decode_base64_board_entry(
        self, data: Mapping[str, Any], before: CachedBoardEntry | None
    ) -> CachedBoardEntry:
        raw_b64 = data.get("content_base64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise BridgeValidationError(
                "Missing required 'board_token' or 'content_base64'.",
                error_code="INVALID_FILE",
            )
        if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        raw_bytes = base64.b64decode("".join(raw_b64.split()), validate=True)
        filename = data.get("filename") or self.headers.get("X-Filename") or "board.epro2"
        inspected = _inspect_board_bytes(
            self.server.board_cache,
            raw_bytes,
            filename,
            force_refresh=True,
            project_uuid=_vcs_opt_str(data, "project_uuid")
            or (before.project_uuid if before else None),
            document_uuid=_vcs_opt_str(data, "document_uuid")
            or (before.document_uuid if before else None),
            project_name=_vcs_opt_str(data, "project_name")
            or (before.project_name if before else None),
            return_path_cache=self.server.return_path_cache,
            impedance_cache=self.server.impedance_cache,
            layout_audit_cache=self.server.layout_audit_cache,
        )
        return self._require_cached_entry(inspected["board_token"])

    def _handle_result_page(self, data):
        token = _vcs_opt_str(data, "board_token")
        if token:
            self._require_cached_entry(token)
        kind = _vcs_opt_str(data, "kind")
        key = _vcs_opt_str(data, "page_id")
        index = data.get("index")
        if kind not in {"channel", "padcheck", "dfm"} or not key or type(index) is not int:
            raise BridgeValidationError("Invalid result page.")
        with self._maybe_enforce_session_routing(data):
            try:
                page = self.server.result_pages.read(
                    vault_key_fingerprint(),
                    token,
                    kind,
                    key,
                    index,
                    session=self._request_session_id(),
                )
            except (KeyError, IndexError) as exc:
                raise BridgeValidationError("结果页已过期或不存在，请重新运行检查。") from exc
        self._send_json(
            HTTPStatus.OK,
            self.ctx.gates._seal_gate_payload(
                dict(ok=True, kind=kind, board_token=token, page_id=key, index=index, items=page)
            ),
        )

    def _handle_thermal(self, body):
        from eprjphys.pipeline import compute_geometry_hash
        from eprjphys.server.thermal_inputs import joule_inputs, joule_rails_inputs, thermal_options
        from eprjphys.server.thermal_study import (
            THERMAL_MESH_MAX_CELLS,
            _ThermalMemoryLimit,
            cached_thermal_catalog,
            cached_thermal_trial,
        )
        from eprjphys.solvers.dc_types import DisconnectedSinksError
        from eprjphys.solvers.loop_ir import GroundReturnDisconnectedError

        data = self._decode_json_object(body)
        # Transport hints must not fragment the physical result cache.
        data.pop("priority", None)
        data.pop("supersede_key", None)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        # Inspect sealed this geometry under the board token. A stack-up
        # override creates a different board and needs its own signature.
        geom_hash = entry.geometry_hash if board is entry.board else ""
        if not geom_hash:
            geom_hash = compute_geometry_hash(board)
        force_refresh = bool(data.get("force_refresh", False))
        catalog = data.get("catalog") is True
        with (
            self._maybe_enforce_session_routing(data),
            contextlib.nullcontext() if catalog else self.server.solve_semaphore,
        ):
            def get_catalog():
                return cached_thermal_catalog(
                    board,
                    geometry_hash=geom_hash,
                    pinout=entry._pins,
                    intent=entry.intent,
                    force_refresh=force_refresh,
                )

            if catalog:
                return dict(ok=True, board_token=entry.board_token, **get_catalog())
            try:
                eff_data = thermal_options(data, entry.intent, get_catalog)
                if any(eff_data.get(k) for k in ("step_path", "obj_path", "kicad_3dmodel_dirs")):
                    import tempfile

                    from eprjphys.orchestration.thermal_inputs import validate_thermal_3d_paths

                    allowed_roots: list[Path] = []
                    if getattr(entry, "managed_workspace_root", None):
                        allowed_roots.append(Path(entry.managed_workspace_root))
                    if getattr(entry, "managed_board_path", None):
                        allowed_roots.append(Path(entry.managed_board_path).parent)
                    if getattr(board, "source_path", None):
                        allowed_roots.append(Path(board.source_path).parent)
                    allowed_roots.extend((Path.cwd(), Path(tempfile.gettempdir())))
                    eff_data = validate_thermal_3d_paths(
                        eff_data,
                        allowed_roots=allowed_roots,
                        base_dir=allowed_roots[0],
                    )
                dc = None
                if eff_data.get("joule"):
                    raw_joule_rails = eff_data.get("joule_rails")
                    if raw_joule_rails is not None:
                        resolved_entries = []
                        for rail_req in raw_joule_rails:
                            terminals = _resolve_cached_rail_inputs(entry, rail_req)
                            r_net = terminals[0]
                            rail = entry.intent.get_rail(r_net)
                            if rail is None and entry.draft_intent:
                                rail = entry.draft_intent.get_rail(r_net)
                            resolved_entries.append(
                                (rail_req, terminals, rail, entry.extra_rail_fields.get(r_net))
                            )
                        dc_list = joule_rails_inputs(board, resolved_entries)
                        dc = dc_list[0] if len(dc_list) == 1 else dc_list
                    else:
                        terminals = _resolve_cached_rail_inputs(entry, eff_data)
                        net = terminals[0]
                        rail = entry.intent.get_rail(net)
                        if rail is None and entry.draft_intent:
                            rail = entry.draft_intent.get_rail(net)
                        dc = joule_inputs(
                            board, eff_data, terminals, rail, entry.extra_rail_fields.get(net),
                        )
            except BridgeValidationError:
                raise
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            try:
                grid_for_trial = entry.power_grid
                if dc is None:
                    # A standalone thermal field has its own memory-bounded
                    # mesh budget, independent of the electrical solver cap.
                    def grid_for_trial(dx):
                        return entry.power_grid(dx, limit=THERMAL_MESH_MAX_CELLS)
                result = cached_thermal_trial(
                    board,
                    eff_data,
                    grid_for_trial,
                    dc,
                    geometry_hash=geom_hash,
                    pinout=entry._pins,
                    intent=entry.intent,
                    force_refresh=force_refresh,
                )
            except _ThermalMemoryLimit as exc:
                message = (
                    "当前可用内存不足，请将热网格调至 1 mm 或释放内存后重试。"
                    if float(eff_data.get("dx_mm", 0.5)) < 1
                    else "当前可用内存不足，请释放内存后重试。"
                )
                raise BridgeValidationError(
                    str(exc),
                    error_code="THERMAL_MEMORY_LIMIT",
                    user_title="热分析可用内存不足",
                    user_message=message,
                    hints=["可先关闭其他计算任务，再按原精度重试。"],
                ) from exc
            except GroundReturnDisconnectedError as exc:
                raise BridgeValidationError(
                    str(exc),
                    error_code="GROUND_RETURN_DISCONNECTED",
                    user_title="地回流求解网格不连通",
                    user_message=str(exc),
                    hints=[
                        "检查电源与负载的回流焊盘之间是否有相连的铺铜、走线和过孔。",
                        "若 PCB 中确认连通，可缩小网格步长后再次核对。",
                    ],
                ) from exc
            except DisconnectedSinksError as exc:
                raise BridgeValidationError(
                    str(exc),
                    error_code="DISCONNECTED_SINKS",
                    user_message="当前求解网格中，所选供电网络的负载端与电源端不连通。",
                ) from exc
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            scenario_key = result.get("scenario_key")
            if isinstance(scenario_key, str) and scenario_key:
                entry.last_thermal_scenario_key = scenario_key
                entry.last_thermal_geometry_hash = geom_hash
            return dict(ok=True, board_token=entry.board_token, **result)

    def _require_thermal_volume(self, data):
        from eprjphys.pipeline import compute_geometry_hash
        from eprjphys.server.thermal_study import resolve_cached_thermal_volume

        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        geom_hash = entry.geometry_hash if board is entry.board else ""
        if not geom_hash:
            geom_hash = compute_geometry_hash(board)
        raw_vk = data.get("volume_key")
        volume_key = str(raw_vk).strip() if isinstance(raw_vk, str) and raw_vk.strip() else None
        if raw_vk is not None and volume_key is None:
            raise BridgeValidationError("无效的 volume_key 参数")
        if volume_key is not None:
            vol = resolve_cached_thermal_volume(geom_hash, volume_key=volume_key)
        else:
            active_scenario_key = (
                entry.last_thermal_scenario_key
                if entry.last_thermal_scenario_key and entry.last_thermal_geometry_hash == geom_hash
                else None
            )
            vol = resolve_cached_thermal_volume(geom_hash, scenario_key=active_scenario_key)
        if vol is None:
            if volume_key is not None:
                raise BridgeValidationError(
                    f"未找到指定的 thermal volume_key ({volume_key})，缓存可能已失效，请重新运行热检求解。",
                    error_code="THERMAL_VOLUME_NOT_FOUND",
                )
            raise BridgeValidationError(
                "当前板卡尚无缓存的多层热分析结果，请先运行热检求解。",
                error_code="THERMAL_CACHE_MISS",
            )
        return entry, vol

    @staticmethod
    def _parse_spatial_float(data, key: str) -> float:
        raw = data.get(key)
        if raw is None or isinstance(raw, bool):
            raise BridgeValidationError(f"缺少或无效的数值参数: {key}")
        try:
            val = float(raw)
        except (TypeError, ValueError) as exc:
            raise BridgeValidationError(f"无效的数值参数 {key}: {raw}") from exc
        if not math.isfinite(val):
            raise BridgeValidationError(f"参数 {key} 必须为有限数值")
        return val

    @classmethod
    def _parse_optional_spatial_float(cls, data, key: str) -> float | None:
        if data.get(key) is None:
            return None
        return cls._parse_spatial_float(data, key)

    @staticmethod
    def _parse_optional_spatial_int(data, key: str) -> int | None:
        raw = data.get(key)
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise BridgeValidationError(f"参数 {key} 必须为整数")
        return raw

    def _handle_thermal_probe_point(self, body):
        from eprjphys.server.thermal_study import thermal_probe_point

        data = self._decode_json_object(body)
        entry, vol = self._require_thermal_volume(data)
        x_mm = self._parse_spatial_float(data, "x_mm")
        y_mm = self._parse_spatial_float(data, "y_mm")
        z_mm = self._parse_optional_spatial_float(data, "z_mm")
        time_s = self._parse_optional_spatial_float(data, "time_s")
        snapshot_index = self._parse_optional_spatial_int(data, "snapshot_index")
        with self._maybe_enforce_session_routing(data):
            try:
                payload = thermal_probe_point(
                    vol,
                    x_mm,
                    y_mm,
                    z_mm=z_mm,
                    time_s=time_s,
                    snapshot_index=snapshot_index,
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        return dict(ok=True, board_token=entry.board_token, **payload)

    def _handle_thermal_line_profile(self, body):
        from eprjphys.server.thermal_study import thermal_line_profile

        data = self._decode_json_object(body)
        entry, vol = self._require_thermal_volume(data)
        x0_mm = self._parse_spatial_float(data, "x0_mm")
        y0_mm = self._parse_spatial_float(data, "y0_mm")
        x1_mm = self._parse_spatial_float(data, "x1_mm")
        y1_mm = self._parse_spatial_float(data, "y1_mm")
        n_samples = data.get("n_samples", 64)
        layer = data.get("layer")
        z_mm = self._parse_optional_spatial_float(data, "z_mm")
        time_s = self._parse_optional_spatial_float(data, "time_s")
        snapshot_index = self._parse_optional_spatial_int(data, "snapshot_index")
        with self._maybe_enforce_session_routing(data):
            try:
                payload = thermal_line_profile(
                    vol,
                    x0_mm,
                    y0_mm,
                    x1_mm,
                    y1_mm,
                    layer=layer,
                    n_samples=n_samples,
                    z_mm=z_mm,
                    time_s=time_s,
                    snapshot_index=snapshot_index,
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        return dict(ok=True, board_token=entry.board_token, **payload)

    def _handle_thermal_cross_section(self, body):
        from eprjphys.server.thermal_study import thermal_cross_section

        data = self._decode_json_object(body)
        entry, vol = self._require_thermal_volume(data)
        x0_mm = self._parse_spatial_float(data, "x0_mm")
        y0_mm = self._parse_spatial_float(data, "y0_mm")
        x1_mm = self._parse_spatial_float(data, "x1_mm")
        y1_mm = self._parse_spatial_float(data, "y1_mm")
        n_samples = data.get("n_samples", 32)
        z_mm = self._parse_optional_spatial_float(data, "z_mm")
        time_s = self._parse_optional_spatial_float(data, "time_s")
        snapshot_index = self._parse_optional_spatial_int(data, "snapshot_index")
        with self._maybe_enforce_session_routing(data):
            try:
                payload = thermal_cross_section(
                    vol,
                    x0_mm,
                    y0_mm,
                    x1_mm,
                    y1_mm,
                    n_samples=n_samples,
                    z_mm=z_mm,
                    time_s=time_s,
                    snapshot_index=snapshot_index,
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        return dict(ok=True, board_token=entry.board_token, **payload)

    def _handle_board_study(self, body, action):
        from eprjphys.server.board_studies import study_payload
        from eprjphys.solvers.board_studies import study_stages

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)
        cfg = data.get("config", data)
        if cfg is data:
            cfg = {k: v for k, v in data.items() if k not in {"progressive", "lazy_lanes"}}
        args = (entry.board, entry.intent, action, cfg, "ext_ui")
        options = self._solver_cache_options(
            study_payload, force_refresh=bool(data.get("force_refresh", False))
        )

        if action in {"channel", "waveform"} and data.get("lazy_lanes") is True:

            def summarize(result):
                return self.server.result_pages.channel(
                    vault_key_fingerprint(),
                    entry.board_token,
                    result,
                    session=self._request_session_id(),
                )

            options["project"] = summarize

        def solve(job=None):
            def schedule(resolve, key=None):
                def run():
                    semaphore = self.server.solve_semaphore
                    while not semaphore.acquire(timeout=0.1):
                        if job:
                            job.check()
                    try:
                        if job:
                            job.start(stages[0].id)
                        with (
                            entry.mountings.scope(entry.board),
                            entry.channels.scope(entry.board),
                            entry.layout_review.scope(entry.board),
                        ):
                            return resolve()
                    finally:
                        semaphore.release()

                # A progressive request already owns a scheduler slot. Re-entering
                # the queue here can deadlock when only one slot is available.
                if job:
                    return run()
                return self.server.scheduler.run(
                    self._request_session_id(), action, run, "interactive", key=key
                )

            try:
                if "schedule" in inspect.signature(study_payload).parameters:
                    result = study_payload(
                        *args, schedule=schedule, geometry_hash=entry.geometry_hash, **options
                    )
                else:
                    result = schedule(lambda: study_payload(*args, **options))
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            if job:
                job.check()
            resp = dict(result, board_token=entry.board_token)
            _stamp_performance_metadata(resp, perf_budget)
            return resp

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            if data.get("progressive") is True and action != "readiness":
                stages = study_stages(action)
                return self._start_progressive("study/" + action, stages, solve)
            resp = solve()
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_impedance(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        if "foil_ac" in data:
            from eprjphys.solvers.foil_ac import foil_ac

            if set(data) - {"foil_ac", "performance_mode", "resource_budget_ratio"}:
                raise BridgeValidationError("截面试算不能混用板卡参数")
            try:
                result = foil_ac(data["foil_ac"])
            except ValueError as exc:
                raise BridgeValidationError(str(exc)) from exc
            response = seal_structured_dict(
                {"ok": True, "foil_ac": result}, build_watermark_payload(surface="ext_ui")
            )
            self._send_json(HTTPStatus.OK, response)
            return response
        entry = self._require_cached_entry(data.get("board_token"))
        if "foil_ac_2d" in data:
            from eprjphys.services.signal_service import run_signal_foil_ac_on_board

            allowed_top = {
                "board_token",
                "foil_ac_2d",
                "net",
                "frequency_hz",
                "current_rms_a",
                "temp_c",
                "roughness_model",
                "roughness",
                "rq_um",
                "include_nearby_conductors",
                "include_fields",
                "include_convergence",
                "coupled_thermal",
                "ambient_c",
                "h_top_w_m2k",
                "h_bot_w_m2k",
                "stackup_preset",
                "performance_mode",
                "resource_budget_ratio",
                "target_client_id",
                "target_document_uuid",
            }
            unknown_top = set(data) - allowed_top
            if unknown_top:
                raise BridgeValidationError(
                    "二维截面涡流模式不支持这些参数：" + ", ".join(sorted(unknown_top))
                )
            cfg_raw = data.get("foil_ac_2d")
            if isinstance(cfg_raw, Mapping):
                cfg = dict(cfg_raw)
            elif cfg_raw is True:
                cfg = {}
            else:
                raise BridgeValidationError("foil_ac_2d 必须是对象或 true。")
            net = str(cfg.get("net", data.get("net", "")) or "").strip()
            if not net:
                raise BridgeValidationError("二维截面涡流求解需要指定 net。")
            freq = _parse_finite_float(
                cfg.get("frequency_hz", data.get("frequency_hz", 1e7)),
                "frequency_hz",
                min_val=0.0,
                max_val=1e11,
            )
            current_rms = _parse_finite_float(
                cfg.get("current_rms_a", data.get("current_rms_a", 1.0)),
                "current_rms_a",
                min_val=0.0,
                exclusive_min=True,
                max_val=1e4,
            )
            temp_c = _parse_finite_float(
                cfg.get("temp_c", data.get("temp_c", 25.0)),
                "temp_c",
                min_val=-55.0,
                max_val=250.0,
            )
            roughness_model = str(
                cfg.get("roughness_model", data.get("roughness_model", "huray"))
            ).strip()
            roughness = str(cfg.get("roughness", data.get("roughness", "hvlp"))).strip()
            rq_raw = cfg.get("rq_um", data.get("rq_um"))
            rq_um = (
                _parse_finite_float(rq_raw, "rq_um", min_val=0.0, max_val=100.0)
                if rq_raw is not None
                else None
            )
            raw_preset = cfg.get("stackup_preset", data.get("stackup_preset"))
            eff_preset = (
                str(raw_preset).strip()
                if isinstance(raw_preset, str) and raw_preset.strip()
                else (entry.intent.stackup_preset if entry.intent else None)
            )
            eff_board = (
                apply_stackup_preset(entry.board, eff_preset)
                if eff_preset and entry.board.stackup_preset != eff_preset
                else entry.board
            )
            perf_enabled, perf_ratio = self._resolve_performance_mode(data, eff_board)
            with (
                self._maybe_enforce_session_routing(data),
                performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
                self.server.solve_semaphore,
            ):
                resp = run_signal_foil_ac_on_board(
                    eff_board,
                    net=net,
                    frequency_hz=freq,
                    current_rms_a=current_rms,
                    temp_c=temp_c,
                    roughness_model=roughness_model,
                    roughness=roughness,
                    rq_um=rq_um,
                    include_nearby_conductors=bool(
                        cfg.get(
                            "include_nearby_conductors",
                            data.get("include_nearby_conductors", True),
                        )
                    ),
                    include_fields=bool(
                        cfg.get("include_fields", data.get("include_fields", True))
                    ),
                    include_convergence=bool(
                        cfg.get("include_convergence", data.get("include_convergence", False))
                    ),
                    coupled_thermal=bool(
                        cfg.get("coupled_thermal", data.get("coupled_thermal", False))
                    ),
                    ambient_c=float(cfg.get("ambient_c", data.get("ambient_c", 25.0))),
                    h_top_w_m2k=float(cfg.get("h_top_w_m2k", data.get("h_top_w_m2k", 10.0))),
                    h_bot_w_m2k=float(cfg.get("h_bot_w_m2k", data.get("h_bot_w_m2k", 10.0))),
                    surface="ext_ui",
                )
            resp["board_token"] = entry.board_token
            _stamp_performance_metadata(resp, perf_budget)
            self._send_json(HTTPStatus.OK, resp)
            return resp
        if "route_probe" in data:
            from eprjphys.solvers.route_probe import route_probe

            if set(data) - {
                "board_token", "geometry_hash", "revision", "route_probe",
                "performance_mode", "resource_budget_ratio",
            }:
                raise BridgeValidationError("走线试算不能混用其他模式")
            revision = data.get("revision")
            if not entry.geometry_hash or data.get("geometry_hash") != entry.geometry_hash:
                raise BridgeValidationError("快照几何已变化，请重新同步")
            if type(revision) is not int or not 0 <= revision <= 2**53 - 1:
                raise BridgeValidationError("候选版本无效")
            try:
                probe = route_probe(entry.board, data["route_probe"])
            except ValueError as exc:
                raise BridgeValidationError(str(exc)) from exc
            response = seal_structured_dict(
                dict(ok=True, board_token=entry.board_token, geometry_hash=entry.geometry_hash,
                     revision=revision, route_probe=probe),
                build_watermark_payload(surface="ext_ui"),
            )
            self._send_json(HTTPStatus.OK, response)
            return response
        entry = self._require_cached_entry(data.get("board_token"))
        rules = (
            data.get("rule_overrides")
            if isinstance(data.get("rule_overrides"), Mapping)
            else {}
        )

        raw_nets = data.get("nets")
        nets: list[str] | None = None
        if raw_nets is not None:
            if not isinstance(raw_nets, list):
                raise BridgeValidationError("Parameter 'nets' must be a list of net names.")
            nets = []
            for item in raw_nets:
                if not isinstance(item, str):
                    raise BridgeValidationError("Each entry in 'nets' must be a string.")
                cleaned = item.strip()
                if cleaned:
                    nets.append(cleaned)

        default_er = _parse_finite_float(
            data.get("default_er", rules.get("default_er", DEFAULT_IMPEDANCE_ER)),
            "default_er",
            min_val=1.0,
            max_val=100.0,
        )
        se_target_ohm = _parse_finite_float(
            data.get("se_target_ohm", rules.get("se_target_ohm", DEFAULT_SE_TARGET_OHM)),
            "se_target_ohm",
            min_val=0.0,
            max_val=1000.0,
            exclusive_min=True,
        )
        raw_dp_target = data.get("dp_target_ohm", rules.get("dp_target_ohm"))
        dp_target_ohm = (
            _parse_finite_float(
                raw_dp_target,
                "dp_target_ohm",
                min_val=0.0,
                max_val=1000.0,
                exclusive_min=True,
            )
            if raw_dp_target is not None
            else None
        )
        dp_override_protocol = bool(
            data.get("dp_override_protocol", rules.get("dp_override_protocol", False))
        )
        tolerance_pct = _parse_finite_float(
            data.get("tolerance_pct", rules.get("tolerance_pct", DEFAULT_IMPEDANCE_TOL_PCT)),
            "tolerance_pct",
            min_val=0.0,
            max_val=100.0,
            exclusive_min=True,
        )
        max_skew_ps = _parse_finite_float(
            data.get("max_skew_ps", rules.get("max_skew_ps", DEFAULT_MAX_SKEW_PS)),
            "max_skew_ps",
            min_val=0.0,
            max_val=100_000.0,
        )
        include_soldermask = bool(
            data.get("include_soldermask", rules.get("include_soldermask", True))
        )
        detect_cpwg = bool(data.get("detect_cpwg", rules.get("detect_cpwg", True)))
        top_n = _parse_bounded_int(
            data.get("top_n", DEFAULT_IMPEDANCE_TOP_N),
            "top_n",
            min_val=MIN_TOP_N,
            max_val=MAX_TOP_N,
        )
        force_refresh = bool(data.get("force_refresh", False))

        geometry_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
        entry.geometry_hash = geometry_hash
        raw_preset = data.get("stackup_preset")
        eff_preset = (
            str(raw_preset).strip()
            if isinstance(raw_preset, str) and raw_preset.strip()
            else (entry.intent.stackup_preset if entry.intent else None)
        )
        eff_board = (
            apply_stackup_preset(entry.board, eff_preset)
            if eff_preset and entry.board.stackup_preset != eff_preset
            else entry.board
        )
        imp_geom_key = (
            f"{geometry_hash}:{canonical_json_fingerprint(eff_preset)}"
            if eff_preset
            else geometry_hash
        )
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, eff_board)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            report, cache_hit = _scan_board_impedance_cached(
                eff_board,
                imp_geom_key,
                impedance_cache=self.server.impedance_cache,
                nets=nets,
                default_er=default_er,
                se_target_ohm=se_target_ohm,
                dp_target_ohm=dp_target_ohm,
                dp_override_protocol=dp_override_protocol,
                tolerance_pct=tolerance_pct,
                max_skew_ps=max_skew_ps,
                include_soldermask=include_soldermask,
                detect_cpwg=detect_cpwg,
                top_n=top_n,
                force_refresh=force_refresh,
                schedule=lambda solve: self.server.scheduler.run(
                    self._request_session_id(), "impedance", solve, "interactive"
                ),
            )

        summary = _serialize_impedance_summary(report, top_n=top_n)
        payload = {
            "ok": True,
            "board_token": entry.board_token,
            "geometry_hash": geometry_hash,
            "board_name": report.board_name,
            "cache_hit": cache_hit,
            **summary,
        }
        _stamp_performance_metadata(payload, perf_budget)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_gnd_return_identify(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        raw_gnd = data.get("gnd_net")
        gnd_net = str(raw_gnd).strip() if isinstance(raw_gnd, str) and raw_gnd.strip() else None

        enabled, ratio = self._resolve_performance_mode(data, entry.board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(enabled, ratio=ratio),
            entry.mountings.scope(entry.board),
        ):
            ident = identify_board_gnd_noise(
                entry.board,
                surface="ext_ui",
                gnd_net=gnd_net,
                intent=entry.intent,
                pinout=entry._pins,
                preview=data.get("preview") is True,
                port_cache=entry.port_cache,
                _geometry_hash=entry.geometry_hash,
            )

        payload = {
            "ok": True,
            "board_token": entry.board_token,
            **ident,
        }
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_integrity(self, body):
        from eprjphys.pipeline import preview_autofill, preview_hydrate, run_integrity

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        action = data.get("action")
        files = data.get("files")
        is_autofill = action == "autofill" or (
            action == "hydrate" and (files is None or files == [])
        )
        is_hydrate = action == "hydrate" and not is_autofill
        perf_enabled, perf_ratio = (
            (False, PERFORMANCE_MODE_RATIO)
            if (is_hydrate or is_autofill)
            else self._resolve_performance_mode(data, entry.board)
        )
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            check_solver_cancelled()
            if is_autofill:
                result = preview_autofill(
                    entry.board,
                    intent=entry.intent,
                    edits=data.get("intent"),
                    config=data.get("config"),
                    pinout=entry._pins,
                    draft_intent=entry.draft_intent,
                )
            elif is_hydrate:
                from eprjphys.adapters.pdn_importers import UnsupportedIntentFormatError

                try:
                    result = preview_hydrate(files, entry.intent, data.get("intent"))
                except UnsupportedIntentFormatError as exc:
                    raise BridgeValidationError(
                        str(exc),
                        user_message=(
                            f"不支持导入文件「{exc.filename}」。"
                            "请选择 JSON/YAML 功率树、Touchstone 或 SPICE 模型文件。"
                        ),
                    ) from exc
            else:
                config = data.get("config")
                if action == "zprofile":
                    config = _integrity_sweep_config(
                        config, getattr(entry.intent, "analysis", None)
                    )
                # The outer scheduler binds current_cancel and current_deadline.
                # Keep the solve on this context so every sweep, geometry and
                # linear algebra checkpoint observes the same request event.
                with self.server.solve_semaphore:
                    check_solver_cancelled()
                    result = run_integrity(entry.board, action, intent=entry.intent, config=config)
            check_solver_cancelled()
        result["board_token"] = entry.board_token
        if isinstance(result, dict):
            _stamp_performance_metadata(result, perf_budget)
        self._send_json(HTTPStatus.OK, result)
        return result

    def _handle_stitch_map(self, data):
        import base64
        import zlib

        entry = self._require_cached_entry(data.get("board_token"))
        index = data.get("index")
        with entry.stitch_lock:
            maps = entry.stitch_fields.get(str(data.get("map_id"))) or ()
        if type(index) is not int or not 0 <= index < len(maps):
            raise BridgeValidationError("覆盖图已失效，请重新检查覆盖。")
        raw = zlib.decompress(maps[index])
        self._send_json(HTTPStatus.OK, dict(ok=True, data=base64.b64encode(raw).decode("ascii")))

    def _handle_stitch(self, data, action):
        import zlib

        from eprjphys.pipeline import run_remedy_stitch, run_signal_coverage
        from eprjphys.solvers.stitch_progress import stitch_stages

        entry = self._require_cached_entry(data.get("board_token"))
        plan = action == "plan"
        review = action == "evaluate"
        allowed = {
            "pixel_mm",
            "ground_mm",
            "power_mm",
            "target_distance_mm",
            "f_max_mhz",
            "rise_time_ns",
            "nets",
            "ground_nets",
            "scope",
        }
        allowed.update(
            {"steps", "with_physics", "power_scope", "use_hotspots"}
            if plan
            else {"include_fields", "coverage_scope"}
        )
        options = {k: data[k] for k in allowed if data.get(k) is not None}
        rule_overrides = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), Mapping) else None
        )
        if plan and rule_overrides:
            stitch_float_map = {
                "min_via_drill_mm": "min_via_drill_mm",
                "min_via_pad_mm": "min_via_pad_mm",
                "clearance_mm": "clearance_mm",
                "hole_clearance_mm": "hole_clearance_mm",
                "stitch_via_drill_mm": "default_via_drill_mm",
                "stitch_via_pad_mm": "default_via_pad_mm",
                "default_via_drill_mm": "default_via_drill_mm",
                "default_via_pad_mm": "default_via_pad_mm",
                "default_trace_width_mm": "default_trace_width_mm",
                "min_trace_width_mm": "min_trace_width_mm",
                "max_trace_width_mm": "max_trace_width_mm",
                "j_error_a_mm2": "j_error_a_mm2",
                "via_target_temp_rise_c": "via_target_temp_rise_c",
            }
            for src_k, dst_k in stitch_float_map.items():
                raw_v = rule_overrides.get(src_k)
                if raw_v is not None and dst_k not in options:
                    with contextlib.suppress(TypeError, ValueError):
                        fv = float(raw_v)
                        if math.isfinite(fv) and fv > 0.0:
                            options[dst_k] = fv
            if rule_overrides.get("via_warn_util_pct") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    fv = float(rule_overrides["via_warn_util_pct"])
                    if math.isfinite(fv) and fv > 0.0:
                        options["via_warn_utilization"] = fv / 100.0
            if rule_overrides.get("max_patches_per_kind") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    iv = int(rule_overrides["max_patches_per_kind"])
                    if iv > 0:
                        options["max_patches_per_kind"] = iv
        if data.get("apply"):
            raise ValueError("Write through the native extension command group")
        for key in ("nets", "ground_nets"):
            if key in options and (
                not isinstance(options[key], list)
                or not all(isinstance(n, str) for n in options[key])
            ):
                raise BridgeValidationError(f"Expected an array of names for {key}")
        steps = options.get("steps", ("pad", "power", "return", "ground"))
        if review:
            with entry.stitch_lock:
                snapshot = entry.stitch_previews.get(str(data.get("preview_id")))
            if snapshot is None:
                raise BridgeValidationError("方案已失效，请重新规划。")
            steps = [step for step, _ in snapshot.batches]
            options = dict(with_physics=True, review_preview=snapshot)
        if not isinstance(steps, (str, list, tuple)):
            raise BridgeValidationError("Invalid stitching steps")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, entry.board)
        progressive = data.get("progressive") is True

        def solve(job=None):
            fields, previews = [], []

            def store_map(raw):
                fields.append(zlib.compress(raw, level=1))
                return {"index": len(fields) - 1}

            semaphore = self.server.solve_semaphore
            while not semaphore.acquire(timeout=0.1):
                if job:
                    job.check()
            try:
                if job:
                    job.check()
                if plan or review:
                    result = run_remedy_stitch(
                        entry.board,
                        surface="ext_ui",
                        intent=entry.intent,
                        capture_preview=previews.append if plan else None,
                        **options,
                    )
                else:
                    result = run_signal_coverage(
                        entry.board,
                        surface="ext_ui",
                        store_map=store_map if data.get("lazy_maps") is True else None,
                        **options,
                    )
                if job:
                    job.check()
                payload = {"board_token": entry.board_token, **result}
                with entry.stitch_lock:
                    for name, cache, value in (
                        ("map_id", entry.stitch_fields, fields),
                        ("preview_id", entry.stitch_previews, previews[0] if previews else None),
                    ):
                        if value:
                            token = uuid.uuid4().hex
                            cache[token] = value
                            payload[name] = token
                            while len(cache) > (2 if name == "map_id" else 4):
                                cache.popitem(last=False)
                _stamp_performance_metadata(payload, perf_budget)
                return payload
            finally:
                semaphore.release()

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            if progressive:
                specs = stitch_stages(
                    action,
                    steps,
                    options.get("with_physics"),
                    options.get("use_hotspots"),
                    options.get("coverage_scope", "all"),
                )
                self._start_progressive("stitch/" + action, specs, solve)
                return {"progressive": True}
            payload = solve()
        self._send_json(HTTPStatus.OK, payload)
        return dict(
            layers_bucket=bucket_count(len(entry.board.copper_layers())),
            vias_bucket=bucket_count(len(entry.board.vias)),
            steps_mask=payload.get("steps_mask", 0),
        )

    def _handle_gnd_return_scan(self, data: dict[str, Any]) -> dict[str, Any]:
        entry = self._require_cached_entry(data.get("board_token"))
        force_refresh = bool(data.get("force_refresh", False))
        progressive = data.get("progressive") is True
        # Use the actual GND lattice pitch for the large-project confirmation.
        dx_for_gate = 0.5
        if progressive:
            try:
                dx_for_gate = _parse_finite_float(
                    data.get("dx_mm", 1.5), "dx_mm",
                    min_val=GND_SCAN_MIN_DX_MM, max_val=GND_SCAN_MAX_DX_MM,
                )
            except BridgeValidationError as exc:
                raise BridgeValidationError(str(exc), error_code="INVALID_GND_SCAN_PARAM") from exc
        perf_enabled, perf_ratio = self._resolve_performance_mode(
            data, entry.board, dx_mm=dx_for_gate
        )

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            try:
                cfg = parse_gnd_scan_config(data, strict_bounds=True)
            except (TypeError, OverflowError, ValueError) as exc:
                raise BridgeValidationError(str(exc), error_code="INVALID_GND_SCAN_PARAM") from exc

            def _response(result):
                payload = {"ok": True, "board_token": entry.board_token, **result}
                _stamp_performance_metadata(payload, perf_budget)
                return self.server.decouple_gnd_scan_payload(
                    payload, cursor_freq_hz=cfg.cursor_freq_hz
                )

            def _solve(job=None):
                with self.server.solve_semaphore, entry.mountings.scope(entry.board):
                    if job is not None:
                        job.start("mesh_ports", "读取地回流网格与端口")
                    grid = entry.get_discretization(cfg.dx_mm, cfg.max_ac_cells)
                    if job is not None:
                        job.check()
                    cached_rp = None
                    rp_cache = getattr(self.server, "return_path_cache", None)
                    if not force_refresh and rp_cache is not None and entry.geometry_hash:
                        audit_key = _audit_geometry_key(entry.geometry_hash, entry.intent)
                        perf_active = bool(perf_budget is not None and perf_budget.enabled)
                        rp_keys = (
                            (f"{audit_key}:perf", audit_key)
                            if perf_active
                            else (audit_key, f"{audit_key}:perf")
                        )
                        for rp_key in rp_keys:
                            cached_rp = rp_cache.get(rp_key)
                            if cached_rp is not None:
                                break
                    result = run_gnd_noise_scan(
                        entry.board,
                        port_cache=entry.port_cache,
                        return_geometry=cached_rp,
                        _geometry_hash=entry.geometry_hash,
                        discretization=grid,
                        surface="ext_ui",
                        config=cfg,
                        intent=entry.intent,
                        pinout=entry._pins,
                        **self._solver_cache_options(
                            run_gnd_noise_scan, force_refresh=force_refresh
                        ),
                    )
                payload = _response(result)
                if job is not None:
                    job.start("gnd_scan_full")
                    job.publish("gnd_scan_full", payload, immutable=True)
                    return {}
                return payload

            if progressive:
                for key in ("f_min_hz", "f_max_hz", "f_min_khz", "f_max_mhz"):
                    if data.get(key) is not None:
                        _parse_finite_float(data[key], key, min_val=1e-12)
                if not math.isfinite(cfg.ambient_temp_c):
                    raise BridgeValidationError("Invalid ambient temperature.")
                if cfg.aggressors is not None and not cfg.aggressors:
                    raise BridgeValidationError("At least one aggressor port is required.")
                for key in ("antipad_clearance_mm", "cursor_freq_hz", "default_board_thickness_mm"):
                    if data.get(key) is not None:
                        _parse_finite_float(data[key], key, min_val=0.0)
            probe_fn = getattr(_pipeline, "get_cached_gnd_noise_scan", None)
            probe_opts = self._solver_cache_options(probe_fn) if probe_fn is not None else None
            cached = (
                None
                if force_refresh
                else _cached_gnd_scan(entry, cfg, perf_budget, cache_options=probe_opts)
            )
            if cached is not None:
                payload = _response(cached)
                if progressive:
                    payload["status"] = "done"
            elif progressive:
                warm = entry.has_discretization(cfg.dx_mm, cfg.max_ac_cells, preset=None)
                stages = job_stages(
                    "gnd-return/scan",
                    entry.board,
                    dx_mm=cfg.dx_mm,
                    budget=perf_budget,
                    n_points=cfg.n_points,
                    cache_hits={"mesh_ports"} if warm else set(),
                )
                return self._start_progressive("gnd-return/scan", stages, _solve)
            else:
                payload = self.server.scheduler.run(
                    self._request_session_id(), "gnd_return_scan", _solve, "interactive"
                )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_gnd_return_frame(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        scan_id = (query.get("scan_id") or [""])[0].strip()
        if not scan_id:
            raise BridgeValidationError("Missing scan_id.")

        raw_idx = (query.get("freq_index") or [""])[0].strip()
        raw_hz = (query.get("freq_hz") or [""])[0].strip()
        freq_index: int | None = None
        freq_hz: float | None = None
        if raw_idx:
            if not re.fullmatch(r"-?[0-9]{1,9}", raw_idx):
                raise BridgeValidationError("Invalid freq_index.")
            freq_index = int(raw_idx)
        elif raw_hz:
            try:
                freq_hz = float(raw_hz)
            except ValueError as exc:
                raise BridgeValidationError("Invalid freq_hz.") from exc
            if not math.isfinite(freq_hz) or freq_hz < 0.0:
                raise BridgeValidationError("Invalid freq_hz.")
        else:
            raise BridgeValidationError("Provide freq_index or freq_hz.")

        resolved = self.server.get_gnd_frame(
            scan_id, freq_index=freq_index, freq_hz=freq_hz
        )
        if resolved is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {
                    "ok": False,
                    "error_code": "GND_FRAME_NOT_FOUND",
                    "error": "Ground return frame not found or scan cache evicted.",
                },
            )
            return {"ok": False, "scan_id": scan_id}

        idx, freq_val, frame_out = resolved
        resp: dict[str, Any] = {
            "ok": True,
            "scan_id": scan_id,
            "freq_index": idx,
            "frame": frame_out,
        }
        if freq_val is not None:
            resp["freq_hz"] = freq_val
        self._send_json(HTTPStatus.OK, resp)
        return {"ok": True, "scan_id": scan_id, "freq_index": idx}


    def _handle_study_ibis_boundary(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ibis_boundary_on_board

        data = self._decode_json_object(body)
        token_raw = str(data.get("board_token") or "").strip()
        entry = self._require_cached_entry(token_raw) if token_raw else None
        board = _study_board(entry) if entry is not None else None
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        corners_raw = data.get("corners")
        if corners_raw is not None:
            if not isinstance(corners_raw, list) or not corners_raw:
                raise BridgeValidationError("corners must be a non-empty list of min/typ/max.")
            corners = tuple(str(c) for c in corners_raw)
        else:
            corners = ("min", "typ", "max")

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_signal_ibis_boundary_on_board(
                    board,
                    net=data.get("net"),
                    ibis_path=data.get("ibis_path"),
                    ibis_text=data.get("ibis_text"),
                    model_name=data.get("model_name"),
                    component_name=data.get("component_name"),
                    pin_name=data.get("pin_name"),
                    receiver_ibis_path=data.get("receiver_ibis_path"),
                    receiver_ibis_text=data.get("receiver_ibis_text"),
                    receiver_model_name=data.get("receiver_model_name"),
                    corners=corners,
                    corner=data.get("corner"),
                    load_ohm=float(data.get("load_ohm", 50.0)),
                    load_v=float(data.get("load_v", 0.0)),
                    frequency_hz=float(data.get("frequency_hz", 1e8)),
                    rx_ohm=float(data["rx_ohm"]) if data.get("rx_ohm") is not None else None,
                    include_package=bool(data.get("include_package", True)),
                    temp_c=float(data.get("temp_c", 20.0)),
                    vih_v=float(data["vih_v"]) if data.get("vih_v") is not None else None,
                    vil_v=float(data["vil_v"]) if data.get("vil_v") is not None else None,
                    include_transient=bool(data.get("include_transient", False)),
                    include_prbs_eye=bool(data.get("include_prbs_eye", False)),
                    bit_rate_gbps=float(data.get("bit_rate_gbps", 1.0)),
                    edge=str(data.get("edge", "rising")),
                    line_model=str(data.get("line_model", "bergeron")),
                    series_r_ohm=float(data.get("series_r_ohm", 0.0)),
                    time_step_check=bool(data.get("time_step_check", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError, FileNotFoundError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        if entry is not None:
            resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    @staticmethod
    def _parse_int_key_float_map(raw: Any, field_name: str) -> dict[int, float] | None:
        if raw is None:
            return None
        if not isinstance(raw, Mapping):
            raise BridgeValidationError(
                f"Parameter '{field_name}' must map integer layer indices to numbers.",
                error_code="INVALID_PARAM",
            )
        out: dict[int, float] = {}
        for k, v in raw.items():
            if isinstance(k, bool):
                raise BridgeValidationError(
                    f"Parameter '{field_name}' has invalid boolean layer index.",
                    error_code="INVALID_PARAM",
                )
            if isinstance(k, int):
                idx = k
            elif isinstance(k, str):
                text = k.strip()
                if not text:
                    raise BridgeValidationError(
                        f"Parameter '{field_name}' has empty layer index key.",
                        error_code="INVALID_PARAM",
                    )
                try:
                    idx = int(text, 10)
                except ValueError as exc:
                    raise BridgeValidationError(
                        f"Parameter '{field_name}' has non-integer layer index {k!r}.",
                        error_code="INVALID_PARAM",
                    ) from exc
            else:
                raise BridgeValidationError(
                    f"Parameter '{field_name}' has invalid layer index {k!r}.",
                    error_code="INVALID_PARAM",
                )
            if isinstance(v, bool):
                raise BridgeValidationError(
                    f"Parameter '{field_name}[{idx}]' must be a finite number.",
                    error_code="INVALID_PARAM",
                )
            try:
                val = float(v)
            except (TypeError, ValueError) as exc:
                raise BridgeValidationError(
                    f"Parameter '{field_name}[{idx}]' must be a finite number.",
                    error_code="INVALID_PARAM",
                ) from exc
            if not math.isfinite(val):
                raise BridgeValidationError(
                    f"Parameter '{field_name}[{idx}]' must be finite.",
                    error_code="INVALID_PARAM",
                )
            out[idx] = val
        return out

    def _handle_study_via_3d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_via_3d_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        levels_raw = data.get("levels", [1, 2, 4])
        if not isinstance(levels_raw, list) or not levels_raw:
            raise BridgeValidationError("levels must be a non-empty list of integers in 1..4.")
        try:
            if any(isinstance(n, bool) for n in levels_raw):
                raise ValueError("levels must be integers, not booleans.")
            levels = tuple(int(n) for n in levels_raw)
        except (TypeError, ValueError) as exc:
            raise BridgeValidationError(
                "levels must be a non-empty list of integers in 1..4."
            ) from exc

        port_currents_a = self._parse_int_key_float_map(
            data.get("port_currents_a"), "port_currents_a"
        )
        port_voltages_v = self._parse_int_key_float_map(
            data.get("port_voltages_v"), "port_voltages_v"
        )
        if isinstance(data.get("via_index"), bool):
            raise BridgeValidationError("via_index must be an integer, not boolean.")

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_via_3d_on_board(
                    board,
                    via_index=(
                        int(data["via_index"]) if data.get("via_index") is not None else None
                    ),
                    net=data.get("net"),
                    assumed_plating_um=(
                        float(data["assumed_plating_um"])
                        if data.get("assumed_plating_um") is not None
                        else None
                    ),
                    assumed_barrel_s_m=float(data.get("assumed_barrel_s_m", 5.8e7)),
                    assume_nominal_copper=bool(data.get("assume_nominal_copper", False)),
                    current_a=(
                        float(data["current_a"]) if data.get("current_a") is not None else None
                    ),
                    port_currents_a=port_currents_a,
                    port_voltages_v=port_voltages_v,
                    levels=levels,
                    assumed_contact_rho_ohm_m2=data.get("assumed_contact_rho_ohm_m2", 0.0),
                    unconnected_inner_pads=str(data.get("unconnected_inner_pads", "antipad")),
                    assumed_fill_sigma_s_per_m=(
                        float(data["assumed_fill_sigma_s_per_m"])
                        if data.get("assumed_fill_sigma_s_per_m") is not None
                        else None
                    ),
                    assumed_fill_k_w_per_mk=(
                        float(data["assumed_fill_k_w_per_mk"])
                        if data.get("assumed_fill_k_w_per_mk") is not None
                        else None
                    ),
                    coupled_thermal=bool(data.get("coupled_thermal", False)),
                    thermal_model=str(data.get("thermal_model", "network")),
                    pulse_duration_ms=(
                        float(data["pulse_duration_ms"])
                        if data.get("pulse_duration_ms") is not None
                        else None
                    ),
                    ambient_temp_c=float(data.get("ambient_temp_c", 25.0)),
                    h_conv_w_per_m2k=float(data.get("h_conv_w_per_m2k", 10.0)),
                    thermal_outer_radius_mm=float(data.get("thermal_outer_radius_mm", 10.0)),
                    fields=bool(data.get("fields", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError, ArithmeticError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_volume(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_volume_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        levels_raw = data.get("levels", [1, 2, 3])
        if not isinstance(levels_raw, list) or not levels_raw:
            raise BridgeValidationError("levels must be a non-empty list of integers.")
        levels = tuple(int(n) for n in levels_raw)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_thermal_volume_on_board(
                    board,
                    refdes=data.get("refdes"),
                    pins=data.get("pins"),
                    bounds_mm=data.get("bounds_mm"),
                    side_mm=float(data.get("side_mm", 6.0)),
                    power_w=float(data.get("power_w", 0.5)),
                    pad_powers_w=data.get("pad_powers_w"),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    top_h_w_m2k=float(data.get("top_h_w_m2k", 10.0)),
                    bottom_h_w_m2k=float(data.get("bottom_h_w_m2k", 10.0)),
                    bottom_isothermal=bool(data.get("bottom_isothermal", False)),
                    emissivity=float(data.get("emissivity", 0.85)),
                    include_radiation=bool(data.get("include_radiation", True)),
                    lateral_bc=str(data.get("lateral_bc", "robin_25d")),
                    global_dx_mm=float(data.get("global_dx_mm", 0.5)),
                    levels=levels,
                    nx_base=int(data.get("nx_base", 12)),
                    max_cells=int(data.get("max_cells", 150_000)),
                    nominal_copper_385=bool(data.get("nominal_copper_385", False)),
                    assume_nominal_materials=bool(data.get("assume_nominal_materials", False)),
                    include_vias=bool(data.get("include_vias", True)),
                    fields=bool(data.get("fields", False)),
                    transient=bool(data.get("transient", False)),
                    duration_s=float(data.get("duration_s", 5.0)),
                    dt_s=float(data.get("dt_s", 0.25)),
                    time_scheme=str(data.get("time_scheme", "crank_nicolson")),
                    waveform=str(data.get("waveform", "step")),
                    heat_s=(
                        float(data["heat_s"]) if data.get("heat_s") is not None else None
                    ),
                    period_s=(
                        float(data["period_s"]) if data.get("period_s") is not None else None
                    ),
                    duty_cycle=(
                        float(data["duty_cycle"]) if data.get("duty_cycle") is not None else None
                    ),
                    optimize_epad_vias=bool(data.get("optimize_epad_vias", False)),
                    target_delta_t_k=float(data.get("target_delta_t_k", 30.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError, ArithmeticError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_step_contact(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import (
            OcpNotInstalledError,
            run_power_step_contact_on_board,
        )

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        refdes = str(data.get("refdes") or "").strip()
        if not refdes:
            raise BridgeValidationError("Missing required field 'refdes'.")

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_step_contact_on_board(
                    board,
                    refdes=refdes,
                    step_path=data.get("step_path"),
                    step_base64=data.get("step_base64"),
                    pre_extracted_faces=data.get("pre_extracted_faces"),
                    pins=data.get("pins"),
                    yaw_deg=(
                        float(data["yaw_deg"]) if data.get("yaw_deg") is not None else None
                    ),
                    x_mm=float(data["x_mm"]) if data.get("x_mm") is not None else None,
                    y_mm=float(data["y_mm"]) if data.get("y_mm") is not None else None,
                    z_mm=float(data["z_mm"]) if data.get("z_mm") is not None else None,
                    mirror_y=(
                        bool(data["mirror_y"]) if data.get("mirror_y") is not None else None
                    ),
                    bond_material=str(data.get("bond_material", "solder")),
                    bond_thickness_um=float(data.get("bond_thickness_um", 50.0)),
                    bond_k_w_mk=float(data.get("bond_k_w_mk", 50.0)),
                    void_fraction=float(data.get("void_fraction", 0.0)),
                    specific_m2k_w=float(data.get("specific_m2k_w", 0.0)),
                    power_w=float(data.get("power_w", 1.0)),
                    solid_pins=data.get("solid_pins"),
                    allow_partial_pins=bool(data.get("allow_partial_pins", False)),
                    allow_curved_edges=bool(data.get("allow_curved_edges", True)),
                    deflection_mm=float(data.get("deflection_mm", 0.002)),
                    pad_temps_c=data.get("pad_temps_c"),
                    package_temp_c=(
                        float(data["package_temp_c"])
                        if data.get("package_temp_c") is not None
                        else None
                    ),
                    run_3d_thermal=bool(data.get("run_3d_thermal", False)),
                    transient_3d=bool(data.get("transient_3d", False)),
                    package_capacitance_j_per_k=float(
                        data.get("package_capacitance_j_per_k", 0.05)
                    ),
                    duration_s=float(data.get("duration_s", 5.0)),
                    dt_s=float(data.get("dt_s", 0.25)),
                    side_mm=float(data.get("side_mm", 6.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    lateral_bc=str(data.get("lateral_bc", "robin_25d")),
                    surface="ext_ui",
                )
            except OcpNotInstalledError:
                raise
            except (ValueError, TypeError, FileNotFoundError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_stress(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_stress_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_thermal_stress_on_board(
                    board,
                    delta_t_k=float(data.get("delta_t_k", 75.0)),
                    ref_temp_c=float(data.get("ref_temp_c", 25.0)),
                    tg_c=float(data.get("tg_c", 140.0)),
                    cte_pkg_ppm_per_k=float(data.get("cte_pkg_ppm_per_k", 6.5)),
                    standoff_mm=float(data.get("standoff_mm", 0.35)),
                    target_cycles=int(data.get("target_cycles", 1000)),
                    bow_limit_pct=float(data.get("bow_limit_pct", 0.75)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_copper_neck(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_copper_neck_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_copper_neck_on_board(
                    board,
                    net=(str(data["net"]).strip() if data.get("net") else None),
                    layer=(str(data["layer"]).strip() if data.get("layer") else None),
                    current_a=float(data.get("current_a", 2.0)),
                    max_temp_c=float(data.get("max_temp_c", 105.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    neck_width_mm=(
                        float(data["neck_width_mm"])
                        if data.get("neck_width_mm") is not None
                        else None
                    ),
                    wide_width_mm=(
                        float(data["wide_width_mm"])
                        if data.get("wide_width_mm") is not None
                        else None
                    ),
                    neck_length_mm=float(data.get("neck_length_mm", 2.0)),
                    pulse_duration_s=(
                        float(data["pulse_duration_s"])
                        if data.get("pulse_duration_s") is not None
                        else None
                    ),
                    pulse_current_a=(
                        float(data["pulse_current_a"])
                        if data.get("pulse_current_a") is not None
                        else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_diff_mode(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_diff_mode_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        pos_net = str(data.get("pos_net") or "").strip()
        neg_net = str(data.get("neg_net") or "").strip()
        if not pos_net or not neg_net:
            raise BridgeValidationError("Missing required fields 'pos_net' and 'neg_net'.")

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_signal_diff_mode_on_board(
                    board,
                    pos_net=pos_net,
                    neg_net=neg_net,
                    f_min_hz=float(data.get("f_min_hz", 1.0e8)),
                    f_max_hz=float(data.get("f_max_hz", 1.0e10)),
                    n_points=int(data.get("n_points", 100)),
                    s_cd21_limit_db=float(data.get("s_cd21_limit_db", -20.0)),
                    f_nyquist_hz=(
                        float(data["f_nyquist_hz"])
                        if data.get("f_nyquist_hz") is not None
                        else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_signoff_dossier(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.multiphysics_signoff import (
            build_multiphysics_signoff_dossier,
            render_signoff_markdown,
        )
        from eprjphys.services.power_service import (
            run_power_copper_neck_on_board,
            run_power_thermal_stress_on_board,
        )
        from eprjphys.services.signal_service import run_signal_diff_mode_on_board

        data = self._decode_json_object(body)
        explicit_studies = data.get("studies")
        board_token = data.get("board_token")
        board_name = str(data.get("board_name") or "").strip()

        if explicit_studies is not None:
            if not isinstance(explicit_studies, Mapping) or not explicit_studies:
                raise BridgeValidationError("'studies' must be a non-empty JSON object.")
            try:
                dossier = build_multiphysics_signoff_dossier(
                    board_name or "board", explicit_studies, surface="ext_ui"
                )
                md = render_signoff_markdown(dossier)
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
            resp: dict[str, Any] = {"ok": True, "dossier": dossier, "markdown": md}
            if board_token:
                resp["board_token"] = str(board_token)
            self._send_json(HTTPStatus.OK, resp)
            return resp

        if not board_token:
            raise BridgeValidationError(
                "Provide either non-empty 'studies' or 'board_token'."
            )
        entry = self._require_cached_entry(board_token)
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                studies_map: dict[str, Any] = {
                    "thermal_stress": run_power_thermal_stress_on_board(
                        board,
                        delta_t_k=float(data.get("delta_t_k", 75.0)),
                        surface="ext_ui",
                    ),
                    "copper_neck": run_power_copper_neck_on_board(
                        board,
                        net=(str(data["net"]).strip() if data.get("net") else None),
                        current_a=float(data.get("current_a", 1.5)),
                        max_temp_c=float(data.get("max_temp_c", 125.0)),
                        surface="ext_ui",
                    ),
                }
                pos_net = str(data.get("pos_net") or "").strip()
                neg_net = str(data.get("neg_net") or "").strip()
                if pos_net and neg_net:
                    studies_map["diff_mode"] = run_signal_diff_mode_on_board(
                        board,
                        pos_net=pos_net,
                        neg_net=neg_net,
                        surface="ext_ui",
                    )
                    if bool(data.get("include_emi", False)):
                        from eprjphys.services.signal_service import (
                            run_signal_emi_radiated_on_board,
                        )

                        studies_map["emi_radiated"] = run_signal_emi_radiated_on_board(
                            board,
                            pos_net=pos_net,
                            neg_net=neg_net,
                            surface="ext_ui",
                        )
                if bool(data.get("include_cavity", False)):
                    from eprjphys.services.power_service import run_power_pdn_cavity_on_board

                    studies_map["pdn_cavity"] = run_power_pdn_cavity_on_board(
                        board, surface="ext_ui"
                    )
                if bool(data.get("include_mlcc_derating", False)):
                    from eprjphys.services.power_service import run_power_mlcc_derating_on_board

                    rail_v = data.get("rail_voltages_v")
                    if isinstance(rail_v, Mapping) and rail_v:
                        studies_map["mlcc_derating"] = run_power_mlcc_derating_on_board(
                            board,
                            rail_voltages_v={str(k): float(v) for k, v in rail_v.items()},
                            surface="ext_ui",
                        )
                if bool(data.get("include_copper_fusing", False)):
                    from eprjphys.services.power_service import run_power_copper_fusing_on_board

                    fault_i = data.get("net_fault_currents_a")
                    if isinstance(fault_i, Mapping) and fault_i:
                        studies_map["copper_fusing"] = run_power_copper_fusing_on_board(
                            board,
                            net_fault_currents_a={str(k): float(v) for k, v in fault_i.items()},
                            surface="ext_ui",
                        )
                if bool(data.get("include_stencil_dfm", False)):
                    from eprjphys.services.power_service import run_power_stencil_dfm_on_board

                    studies_map["stencil_dfm"] = run_power_stencil_dfm_on_board(
                        board, surface="ext_ui"
                    )
                if bool(data.get("include_hv_creepage", False)):
                    from eprjphys.services.power_service import run_power_hv_creepage_on_board

                    hv_v = data.get("hv_net_voltages_v")
                    if isinstance(hv_v, Mapping) and len(hv_v) >= 2:
                        studies_map["hv_creepage"] = run_power_hv_creepage_on_board(
                            board,
                            net_voltages_v={str(k): float(v) for k, v in hv_v.items()},
                            surface="ext_ui",
                        )
                dossier = build_multiphysics_signoff_dossier(
                    board_name or str(getattr(board, "name", "board")),
                    studies_map,
                    surface="ext_ui",
                )
                md = render_signoff_markdown(dossier)
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp = {
            "ok": True,
            "board_token": entry.board_token,
            "dossier": dossier,
            "markdown": md,
        }
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pdn_cavity(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pdn_cavity_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_pdn_cavity_on_board(
                    board,
                    f_min_hz=float(data.get("f_min_hz", 1.0e7)),
                    f_max_hz=float(data.get("f_max_hz", 3.0e9)),
                    n_points=int(data.get("n_points", 120)),
                    max_mode_m=int(data.get("max_mode_m", 8)),
                    max_mode_n=int(data.get("max_mode_n", 8)),
                    tan_delta=float(data.get("tan_delta", 0.018)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_compact_rc(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_compact_rc

        data = self._decode_json_object(body)
        times_s = data.get("times_s")
        z_th_k_w = data.get("z_th_k_w")
        if not isinstance(times_s, list) or not isinstance(z_th_k_w, list) or not times_s:
            raise BridgeValidationError(
                "Fields 'times_s' and 'z_th_k_w' must be non-empty arrays."
            )
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_compact_rc(
                    times_s=[float(x) for x in times_s],
                    z_th_k_w=[float(x) for x in z_th_k_w],
                    n_stages=int(data.get("n_stages", 5)),
                    subckt_name=str(data.get("subckt_name") or "EPRJPHYS_THERMAL"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_emi_radiated(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_emi_radiated_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)

        pos_net = str(data.get("pos_net") or "").strip()
        neg_net = str(data.get("neg_net") or "").strip()
        if not pos_net or not neg_net:
            raise BridgeValidationError("Missing required fields 'pos_net' and 'neg_net'.")

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_signal_emi_radiated_on_board(
                    board,
                    pos_net=pos_net,
                    neg_net=neg_net,
                    diff_voltage_v=float(data.get("diff_voltage_v", 0.4)),
                    z_diff_ohm=float(data.get("z_diff_ohm", 100.0)),
                    cable_length_mm=float(data.get("cable_length_mm", 150.0)),
                    loop_area_mm2=float(data.get("loop_area_mm2", 20.0)),
                    standard=str(data.get("standard", "cispr32_class_b_3m")),
                    f_min_hz=float(data.get("f_min_hz", 30.0e6)),
                    f_max_hz=float(data.get("f_max_hz", 1.0e9)),
                    n_points=int(data.get("n_points", 80)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_si_equalization(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_equalization

        data = self._decode_json_object(body)
        raw_temps = data.get("temps_c")
        temps_c = (
            [float(t) for t in raw_temps]
            if isinstance(raw_temps, list) and raw_temps
            else (25.0, 85.0, 105.0)
        )
        with self.server.solve_semaphore:
            try:
                resp = run_signal_equalization(
                    length_mm=float(data.get("length_mm", 150.0)),
                    bit_rate_hz=float(data.get("bit_rate_hz", 16.0e9)),
                    temps_c=temps_c,
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    er=float(data.get("er", 4.2)),
                    eps_eff=float(data.get("eps_eff", 3.3)),
                    tan_delta=float(data.get("tan_delta", 0.018)),
                    roughness=str(data.get("roughness", "hvlp")),
                    dfe_taps=int(data.get("dfe_taps", 1)),
                    dfe_limit_v=float(data.get("dfe_limit_v", 0.12)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_hv_creepage(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_hv_creepage_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        raw_volts = data.get("net_voltages_v")
        if not isinstance(raw_volts, Mapping) or len(raw_volts) < 2:
            raise BridgeValidationError(
                "Field 'net_voltages_v' must map at least 2 net names to voltages."
            )
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                net_volts = {str(k): float(v) for k, v in raw_volts.items()}
                resp = run_power_hv_creepage_on_board(
                    board,
                    net_voltages_v=net_volts,
                    standard=str(data.get("standard", "iec60664")),
                    conductor_class=str(data.get("conductor_class", "external_coated")),
                    pollution_degree=int(data.get("pollution_degree", 2)),
                    material_group=str(data.get("material_group", "IIIa")),
                    insulation=str(data.get("insulation", "basic")),
                    altitude_m=float(data.get("altitude_m", 2000.0)),
                    min_slot_width_mm=float(data.get("min_slot_width_mm", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_peec_loop(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_peec_loop_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        power_net = str(data.get("power_net") or "").strip()
        if not power_net:
            raise BridgeValidationError("Missing required field 'power_net'.")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_peec_loop_on_board(
                    board,
                    power_net=power_net,
                    return_net=str(data.get("return_net") or "GND").strip(),
                    max_segments=int(data.get("max_segments", 36)),
                    di_dt_a_per_ns=(
                        float(data["di_dt_a_per_ns"])
                        if data.get("di_dt_a_per_ns") is not None
                        else None
                    ),
                    c_oss_pf=(
                        float(data["c_oss_pf"]) if data.get("c_oss_pf") is not None else None
                    ),
                    v_bus_v=(
                        float(data["v_bus_v"]) if data.get("v_bus_v") is not None else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_vector_fit(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_vector_fit

        data = self._decode_json_object(body)
        f_hz = data.get("f_hz")
        re_v = data.get("response_re")
        im_v = data.get("response_im")
        if (
            not isinstance(f_hz, list)
            or not isinstance(re_v, list)
            or not isinstance(im_v, list)
            or not f_hz
        ):
            raise BridgeValidationError(
                "Fields 'f_hz', 'response_re', and 'response_im' must be non-empty arrays."
            )
        with self.server.solve_semaphore:
            try:
                resp = run_signal_vector_fit(
                    f_hz=[float(x) for x in f_hz],
                    response_re=[float(x) for x in re_v],
                    response_im=[float(x) for x in im_v],
                    n_poles=int(data.get("n_poles", 8)),
                    domain=str(data.get("domain", "s")),
                    extract_delay=bool(data.get("extract_delay", True)),
                    subckt_name=str(data.get("subckt_name") or "EPRJPHYS_VF"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mlcc_derating(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_mlcc_derating_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        raw_rails = data.get("rail_voltages_v")
        if not isinstance(raw_rails, Mapping) or not raw_rails:
            raise BridgeValidationError("Field 'rail_voltages_v' must be a non-empty object.")
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_mlcc_derating_on_board(
                    board,
                    rail_voltages_v={str(k): float(v) for k, v in raw_rails.items()},
                    temp_c=float(data.get("temp_c", 65.0)),
                    default_dielectric=str(data.get("default_dielectric", "X7R")),
                    default_rated_v=float(data.get("default_rated_v", 16.0)),
                    max_voltage_ratio=float(data.get("max_voltage_ratio", 0.8)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_copper_fusing(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_copper_fusing_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        raw_faults = data.get("net_fault_currents_a")
        if not isinstance(raw_faults, Mapping) or not raw_faults:
            raise BridgeValidationError(
                "Field 'net_fault_currents_a' must be a non-empty object."
            )
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_copper_fusing_on_board(
                    board,
                    net_fault_currents_a={str(k): float(v) for k, v in raw_faults.items()},
                    fault_duration_s=float(data.get("fault_duration_s", 0.01)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    max_temp_c=float(data.get("max_temp_c", 105.0)),
                    safety_factor=float(data.get("safety_factor", 1.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_smps_stability(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_smps_stability

        data = self._decode_json_object(body)
        for req in ("l_f_h", "c_f_f", "v_in_v", "p_out_w"):
            if data.get(req) is None:
                raise BridgeValidationError(f"Missing required field {req!r}.")
        with self.server.solve_semaphore:
            try:
                resp = run_power_smps_stability(
                    l_f_h=float(data["l_f_h"]),
                    c_f_f=float(data["c_f_f"]),
                    v_in_v=float(data["v_in_v"]),
                    p_out_w=float(data["p_out_w"]),
                    r_l_ohm=float(data.get("r_l_ohm", 0.02)),
                    r_c_ohm=float(data.get("r_c_ohm", 0.01)),
                    c_d_f=float(data.get("c_d_f", 0.0)),
                    r_d_ohm=float(data.get("r_d_ohm", 0.0)),
                    efficiency=float(data.get("efficiency", 0.90)),
                    f_bw_hz=float(data.get("f_bw_hz", 50.0e3)),
                    target_margin_db=float(data.get("target_margin_db", 6.0)),
                    auto_design_damper=bool(data.get("auto_design_damper", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_stencil_dfm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_stencil_dfm_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_stencil_dfm_on_board(
                    board,
                    stencil_thickness_mm=float(data.get("stencil_thickness_mm", 0.12)),
                    ar_min=float(data.get("ar_min", 0.66)),
                    asp_min=float(data.get("asp_min", 1.50)),
                    epad_min_dim_mm=float(data.get("epad_min_dim_mm", 2.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_impedance_yield(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_impedance_yield

        data = self._decode_json_object(body)
        for req in ("topology", "target_ohm"):
            if data.get(req) is None:
                raise BridgeValidationError(f"Missing required field {req!r}.")
        with self.server.solve_semaphore:
            try:
                resp = run_signal_impedance_yield(
                    topology=str(data["topology"]),
                    target_ohm=float(data["target_ohm"]),
                    tolerance_pct=float(data.get("tolerance_pct", 10.0)),
                    w_mm=float(data.get("w_mm", 0.2)),
                    h_mm=float(data.get("h_mm", 0.1)),
                    t_mm=float(data.get("t_mm", 0.035)),
                    er=float(data.get("er", 4.2)),
                    s_mm=float(data.get("s_mm", 0.15)),
                    w_tol_mm=float(data.get("w_tol_mm", 0.015)),
                    h_tol_pct=float(data.get("h_tol_pct", 10.0)),
                    t_tol_pct=float(data.get("t_tol_pct", 10.0)),
                    er_tol_pct=float(data.get("er_tol_pct", 4.0)),
                    s_tol_mm=float(data.get("s_tol_mm", 0.015)),
                    n_samples=int(data.get("n_samples", 2000)),
                    seed=int(data.get("seed", 42)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ibis_multidrop(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ibis_multidrop

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_ibis_multidrop(
                    ibis_text=str(data.get("ibis_text") or ""),
                    topology=str(data.get("topology", "tbranch")),
                    model_name=data.get("model_name"),
                    edge=str(data.get("edge", "rising")),
                    corner=str(data.get("corner", "typ")),
                    series_r_ohm=float(data.get("series_r_ohm", 0.0)),
                    trunk=data.get("trunk"),
                    branches=data.get("branches"),
                    segments=data.get("segments"),
                    drops=data.get("drops"),
                    dt_s=float(data["dt_s"]) if data.get("dt_s") is not None else None,
                    t_stop_s=float(data["t_stop_s"]) if data.get("t_stop_s") is not None else None,
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_via_reliability(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_via_reliability

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_via_reliability(
                    drill_mm=float(data.get("drill_mm", 0.30)),
                    plating_mm=float(data.get("plating_mm", 0.025)),
                    pad_mm=float(data.get("pad_mm", 0.60)),
                    layer_thicknesses_mm=data.get("layer_thicknesses_mm", [0.035, 0.035]),
                    dielectric_gaps_mm=data.get("dielectric_gaps_mm", [1.50]),
                    current_a=float(data.get("current_a", 2.0)),
                    refinement=int(data.get("refinement", 1)),
                    thermal_model=str(data.get("thermal_model", "network")),
                    ambient_temp_c=float(data.get("ambient_temp_c", 25.0)),
                    h_conv_w_per_m2k=float(data.get("h_conv_w_per_m2k", 15.0)),
                    thermal_outer_radius_mm=float(data.get("thermal_outer_radius_mm", 8.0)),
                    tg_c=float(data.get("tg_c", 150.0)),
                    cte_z_below_tg_ppm_per_k=float(data.get("cte_z_below_tg_ppm_per_k", 65.0)),
                    cte_z_above_tg_ppm_per_k=float(data.get("cte_z_above_tg_ppm_per_k", 250.0)),
                    target_cycles=int(data.get("target_cycles", 1000)),
                    t_low_c=float(data["t_low_c"]) if data.get("t_low_c") is not None else None,
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_step_compact_rc(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import (
            OcpNotInstalledError,
            run_power_step_contact_on_board,
        )

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        refdes = str(data.get("refdes") or "").strip()
        if not refdes:
            raise BridgeValidationError("Missing required field 'refdes'.")
        with self.server.solve_semaphore:
            try:
                resp = run_power_step_contact_on_board(
                    board,
                    refdes=refdes,
                    step_path=data.get("step_path"),
                    step_base64=data.get("step_base64"),
                    pre_extracted_faces=data.get("pre_extracted_faces"),
                    pins=data.get("pins"),
                    solid_pins=data.get("solid_pins"),
                    bond_material=str(data.get("bond_material", "solder")),
                    bond_thickness_um=float(data.get("bond_thickness_um", 50.0)),
                    bond_k_w_mk=float(data.get("bond_k_w_mk", 50.0)),
                    void_fraction=float(data.get("void_fraction", 0.0)),
                    specific_m2k_w=float(data.get("specific_m2k_w", 0.0)),
                    power_w=float(data.get("power_step_w", data.get("power_w", 0.5))),
                    compact_rc=True,
                    n_stages=int(data.get("n_stages", 4)),
                    subckt_name=str(data.get("subckt_name", "STEP_PKG_THERMAL")),
                    assume_nominal_materials=bool(data.get("assume_nominal_materials", False)),
                    package_capacitance_j_per_k=float(
                        data.get("package_capacitance_j_per_k", 0.05)
                    ),
                    duration_s=float(data.get("duration_s", 2.0)),
                    dt_s=float(data.get("dt_s", 0.25)),
                    side_mm=float(data.get("side_mm", 8.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    lateral_bc=str(data.get("lateral_bc", "robin_25d")),
                    surface="ext_ui",
                )
            except OcpNotInstalledError:
                raise
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_homogenization(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_homogenization

        data = self._decode_json_object(body)
        token_raw = str(data.get("board_token") or "").strip()
        board = _study_board(self._require_cached_entry(token_raw)) if token_raw else None
        roi_raw = data.get("roi_bounds_mm")
        roi_bounds = (
            tuple(float(v) for v in roi_raw)
            if isinstance(roi_raw, list) and len(roi_raw) == 4
            else None
        )
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_homogenization(
                    board=board,
                    layers=data.get("layers"),
                    roi_bounds_mm=roi_bounds,  # type: ignore[arg-type]
                    via_count=int(data.get("via_count", 0)),
                    via_drill_mm=float(data.get("via_drill_mm", 0.30)),
                    via_plating_mm=float(data.get("via_plating_mm", 0.025)),
                    roi_area_mm2=float(data.get("roi_area_mm2", 100.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mtl_crosstalk(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_mtl_crosstalk

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_mtl_crosstalk(
                    f_start_ghz=float(data.get("f_start_ghz", 0.1)),
                    f_stop_ghz=float(data.get("f_stop_ghz", 5.0)),
                    n_points=int(data.get("n_points", 25)),
                    length_m=float(data.get("length_m", 0.05)),
                    n_lines=int(data.get("n_lines", 4)),
                    width_mm=float(data.get("width_mm", 0.15)),
                    spacing_mm=float(data.get("spacing_mm", 0.20)),
                    height_mm=float(data.get("height_mm", 0.12)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    er=float(data.get("er", 4.3)),
                    tan_d=float(data.get("tan_d", 0.02)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    victim_index=int(data.get("victim_index", 0)),
                    freqs_ghz=data.get("freqs_ghz"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_surge_copper(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_surge_copper

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_surge_copper(
                    v_surge_v=float(data.get("v_surge_v", 1000.0)),
                    r_gen_ohm=float(data.get("r_gen_ohm", 2.0)),
                    waveform=str(data.get("waveform", "1_2_50us")),
                    trace_width_mm=float(data.get("trace_width_mm", 0.50)),
                    trace_thickness_mm=float(data.get("trace_thickness_mm", 0.035)),
                    trace_length_mm=float(data.get("trace_length_mm", 25.0)),
                    clamp_v_br_v=float(data.get("clamp_v_br_v", 24.0)),
                    clamp_r_dyn_ohm=float(data.get("clamp_r_dyn_ohm", 0.5)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    max_temp_c=float(data.get("max_temp_c", 125.0)),
                    fusing_margin_factor=float(data.get("fusing_margin_factor", 0.50)),
                    duration_us=float(data.get("duration_us", 150.0)),
                    dt_us=float(data.get("dt_us", 0.1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ibis_ssn(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ibis_ssn

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_ibis_ssn(
                    ibis_text=str(data.get("ibis_text") or ""),
                    n_aggressors=int(data.get("n_aggressors", 4)),
                    edge=str(data.get("edge", "falling")),
                    victim_state=str(data.get("victim_state", "low")),
                    corner=str(data.get("corner", "typ")),
                    r_vdd_ohm=float(data.get("r_vdd_ohm", 0.05)),
                    l_vdd_nh=float(data.get("l_vdd_nh", 1.5)),
                    r_gnd_ohm=float(data.get("r_gnd_ohm", 0.05)),
                    l_gnd_nh=float(data.get("l_gnd_nh", 1.5)),
                    c_pkg_nf=float(data.get("c_pkg_nf", 0.2)),
                    r_load_ohm=float(data.get("r_load_ohm", 50.0)),
                    v_term_v=float(data.get("v_term_v", 0.0)),
                    c_load_pf=float(data.get("c_load_pf", 5.0)),
                    dt_s=float(data["dt_s"]) if data.get("dt_s") is not None else None,
                    t_stop_s=float(data["t_stop_s"]) if data.get("t_stop_s") is not None else None,
                    model_name=data.get("model_name"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_placement(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_placement

        data = self._decode_json_object(body)
        bounds_raw = data.get("board_bounds_mm", [0.0, 0.0, 40.0, 40.0])
        bounds = (
            tuple(float(v) for v in bounds_raw)
            if isinstance(bounds_raw, list) and len(bounds_raw) == 4
            else (0.0, 0.0, 40.0, 40.0)
        )
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_placement(
                    devices=data.get("devices"),
                    board_bounds_mm=bounds,  # type: ignore[arg-type]
                    min_clearance_mm=float(data.get("min_clearance_mm", 2.0)),
                    k_sheet_w_k=float(data.get("k_sheet_w_k", 0.05)),
                    h_total_w_m2k=float(data.get("h_total_w_m2k", 20.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    optimize=bool(data.get("optimize", True)),
                    max_iters=int(data.get("max_iters", 60)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_power_sequencing(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_sequencing

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_sequencing(
                    rails=data.get("rails"),
                    v_bus_v=float(data.get("v_bus_v", 5.0)),
                    r_bus_ohm=float(data.get("r_bus_ohm", 0.15)),
                    c_bus_uf=float(data.get("c_bus_uf", 220.0)),
                    uvlo_v=float(data.get("uvlo_v", 4.5)),
                    duration_ms=float(data.get("duration_ms", 10.0)),
                    dt_ms=float(data.get("dt_ms", 0.02)),
                    optimize=bool(data.get("optimize", False)),
                    stagger_step_ms=float(data.get("stagger_step_ms", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_return_via_spacing(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_return_via_spacing

        data = self._decode_json_object(body)
        token_raw = str(data.get("board_token") or "").strip()
        board = _study_board(self._require_cached_entry(token_raw)) if token_raw else None
        with self.server.solve_semaphore:
            try:
                resp = run_signal_return_via_spacing(
                    board=board,
                    net=data.get("net"),
                    f_max_ghz=float(data.get("f_max_ghz", 5.0)),
                    er=float(data.get("er", 4.3)),
                    via_height_mm=float(data.get("via_height_mm", 1.6)),
                    via_drill_mm=float(data.get("via_drill_mm", 0.30)),
                    stitch_distance_mm=float(data.get("stitch_distance_mm", 1.5)),
                    n_stitch_vias=int(data.get("n_stitch_vias", 1)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    guard_divisor=float(data.get("guard_divisor", 10.0)),
                    gnd_net=data.get("gnd_net"),
                    max_stitch_dist_mm=(
                        float(data["max_stitch_dist_mm"])
                        if data.get("max_stitch_dist_mm") is not None
                        else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_parallel_bus(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_parallel_bus

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_parallel_bus(
                    paths=data.get("paths"),
                    total_current_a=float(data.get("total_current_a", 4.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    coupling_matrix_k_w=data.get("coupling_matrix_k_w"),
                    evaluate_contingency=bool(data.get("evaluate_contingency", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_serpentine_delay(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_serpentine_delay

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_serpentine_delay(
                    n_legs=int(data.get("n_legs", 4)),
                    leg_length_mm=float(data.get("leg_length_mm", 10.0)),
                    width_mm=float(data.get("width_mm", 0.15)),
                    spacing_mm=float(data.get("spacing_mm", 0.20)),
                    height_mm=float(data.get("height_mm", 0.12)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    er=float(data.get("er", 4.3)),
                    tan_d=float(data.get("tan_d", 0.02)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    freqs_ghz=data.get("freqs_ghz"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_soldermask_effect(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_soldermask_effect

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_soldermask_effect(
                    width_mm=float(data.get("width_mm", 0.20)),
                    height_mm=float(data.get("height_mm", 0.12)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    er_sub=float(data.get("er_sub", 4.3)),
                    soldermask_thickness_um=float(data.get("soldermask_thickness_um", 20.0)),
                    soldermask_er=float(data.get("soldermask_er", 3.8)),
                    soldermask_k_w_mk=float(data.get("soldermask_k_w_mk", 0.22)),
                    coating_type=str(data.get("coating_type", "acrylic")),
                    coating_thickness_um=float(data.get("coating_thickness_um", 50.0)),
                    h_conv_w_m2k=float(data.get("h_conv_w_m2k", 10.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_esd_models(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_esd_models

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_esd_models(
                    hbm_v=float(data.get("hbm_v", 2000.0)),
                    cdm_v=float(data.get("cdm_v", 500.0)),
                    mm_v=float(data.get("mm_v", 200.0)),
                    dut_v_hold_v=float(data.get("dut_v_hold_v", 5.0)),
                    dut_r_on_ohm=float(data.get("dut_r_on_ohm", 2.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_relief(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_relief

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_relief(
                    pad_diameter_mm=float(data.get("pad_diameter_mm", 1.2)),
                    antipad_gap_mm=float(data.get("antipad_gap_mm", 0.35)),
                    spoke_width_mm=float(data.get("spoke_width_mm", 0.30)),
                    copper_thickness_mm=float(data.get("copper_thickness_mm", 0.035)),
                    current_a=float(data.get("current_a", 3.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    r_th_plane_k_w=float(data.get("r_th_plane_k_w", 25.0)),
                    max_temp_c=float(data.get("max_temp_c", 105.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_fiber_weave(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_fiber_weave

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_fiber_weave(
                    glass_style=str(data.get("glass_style", "1080")),
                    length_mm=float(data.get("length_mm", 150.0)),
                    pair_pitch_mm=float(data.get("pair_pitch_mm", 0.35)),
                    routing_angle_deg=float(data.get("routing_angle_deg", 0.0)),
                    data_rate_gbps=float(data.get("data_rate_gbps", 10.0)),
                    max_skew_ui=float(data.get("max_skew_ui", 0.10)),
                    z_diff_ohm=float(data.get("z_diff_ohm", 100.0)),
                    z_comm_ohm=float(data.get("z_comm_ohm", 25.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_channel_loss(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_channel_loss

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_channel_loss(
                    length_mm=float(data.get("length_mm", 150.0)),
                    width_mm=float(data.get("width_mm", 0.15)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    z_actual_ohm=float(data.get("z_actual_ohm", 50.0)),
                    f_nyq_ghz=float(data.get("f_nyq_ghz", 5.0)),
                    laminate_tier=str(data.get("laminate_tier", "standard_fr4")),
                    roughness_model=str(data.get("roughness_model", "huray")),
                    n_vias=int(data.get("n_vias", 2)),
                    loss_per_via_db=float(data.get("loss_per_via_db", 0.35)),
                    connector_loss_db=float(data.get("connector_loss_db", 1.0)),
                    budget_db=float(data.get("budget_db", 12.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_via_fill(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_via_fill

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_via_fill(
                    drill_mm=float(data.get("drill_mm", 0.30)),
                    plating_mm=float(data.get("plating_mm", 0.025)),
                    pad_mm=float(data.get("pad_mm", 0.60)),
                    board_thickness_mm=float(data.get("board_thickness_mm", 1.60)),
                    copper_thickness_mm=float(data.get("copper_thickness_mm", 0.035)),
                    current_a=float(data.get("current_a", 3.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    h_conv_w_per_m2k=float(data.get("h_conv_w_per_m2k", 15.0)),
                    refinement=int(data.get("refinement", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_emi_filter(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_emi_filter

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_emi_filter(
                    l_cm_mh=float(data.get("l_cm_mh", 2.0)),
                    l_leak_uh=float(data.get("l_leak_uh", 20.0)),
                    r_dc_ohm=float(data.get("r_dc_ohm", 0.15)),
                    c_winding_pf=float(data.get("c_winding_pf", 15.0)),
                    c_x1_uf=float(data.get("c_x1_uf", 0.22)),
                    c_x2_uf=float(data.get("c_x2_uf", 0.22)),
                    c_y_nf=float(data.get("c_y_nf", 2.2)),
                    esr_x_ohm=float(data.get("esr_x_ohm", 0.05)),
                    esr_y_ohm=float(data.get("esr_y_ohm", 0.10)),
                    esl_cap_nh=float(data.get("esl_cap_nh", 5.0)),
                    v_mains_rms=float(data.get("v_mains_rms", 230.0)),
                    f_mains_hz=float(data.get("f_mains_hz", 50.0)),
                    leakage_limit_ma=float(data.get("leakage_limit_ma", 0.75)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_heatsink_fin(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_heatsink_fin

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_heatsink_fin(
                    base_length_mm=float(data.get("base_length_mm", 50.0)),
                    base_width_mm=float(data.get("base_width_mm", 50.0)),
                    base_thickness_mm=float(data.get("base_thickness_mm", 4.0)),
                    fin_height_mm=float(data.get("fin_height_mm", 25.0)),
                    fin_thickness_mm=float(data.get("fin_thickness_mm", 1.5)),
                    fin_count=int(data.get("fin_count", 10)),
                    k_material_w_mk=float(data.get("k_material_w_mk", 205.0)),
                    power_w=float(data.get("power_w", 15.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    air_velocity_m_s=float(data.get("air_velocity_m_s", 0.0)),
                    emissivity=float(data.get("emissivity", 0.85)),
                    contact_r_k_w=float(data.get("contact_r_k_w", 0.0)),
                    source_x_mm=(
                        float(data["source_x_mm"])
                        if data.get("source_x_mm") is not None
                        else None
                    ),
                    source_y_mm=(
                        float(data["source_y_mm"])
                        if data.get("source_y_mm") is not None
                        else None
                    ),
                    optimize=bool(data.get("optimize", True)),
                    min_fins=int(data.get("min_fins", 3)),
                    max_fins=int(data.get("max_fins", 30)),
                    min_spacing_mm=float(data.get("min_spacing_mm", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_tdr_profile(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_tdr_profile

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_tdr_profile(
                    segments=data.get("segments"),
                    z_ref_ohm=float(data.get("z_ref_ohm", 50.0)),
                    rise_time_ps=float(data.get("rise_time_ps", 35.0)),
                    f_max_ghz=float(data.get("f_max_ghz", 40.0)),
                    load_ohm=float(data.get("load_ohm", 50.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_inductor_loss(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_inductor_loss

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_inductor_loss(
                    inductance_uh=float(data.get("inductance_uh", 4.7)),
                    dcr_25c_mohm=float(data.get("dcr_25c_mohm", 25.0)),
                    i_dc_a=float(data.get("i_dc_a", 5.0)),
                    delta_i_a=float(data.get("delta_i_a", 1.5)),
                    f_sw_khz=float(data.get("f_sw_khz", 500.0)),
                    i_sat_a=float(data.get("i_sat_a", 10.0)),
                    r_th_k_w=float(data.get("r_th_k_w", 22.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    core_volume_cm3=float(data.get("core_volume_cm3", 0.6)),
                    core_material=str(data.get("core_material", "ferrite_power")),
                    ac_resistance_ratio=float(data.get("ac_resistance_ratio", 2.0)),
                    duty_cycle=float(data.get("duty_cycle", 0.5)),
                    t_max_c=float(data.get("t_max_c", 125.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_planar_spiral(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_planar_spiral

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                gnd = data.get("ground_distance_mm")
                resp = run_signal_planar_spiral(
                    n_turns=int(data.get("n_turns", 4)),
                    outer_diameter_mm=float(data.get("outer_diameter_mm", 12.0)),
                    trace_width_mm=float(data.get("trace_width_mm", 0.35)),
                    trace_spacing_mm=float(data.get("trace_spacing_mm", 0.25)),
                    copper_thickness_mm=float(data.get("copper_thickness_mm", 0.035)),
                    n_layers=int(data.get("n_layers", 1)),
                    layer_gap_mm=float(data.get("layer_gap_mm", 0.20)),
                    substrate_er=float(data.get("substrate_er", 4.4)),
                    ground_distance_mm=float(gnd) if gnd is not None else None,
                    freq_mhz=float(data.get("freq_mhz", 13.56)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    roughness_grade=str(data.get("roughness_grade", "standard_ed")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_spreading(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_spreading

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                cx = data.get("source_cx_mm")
                cy = data.get("source_cy_mm")
                kz = data.get("k_z_w_mk")
                resp = run_power_thermal_spreading(
                    plate_x_mm=float(data.get("plate_x_mm", 40.0)),
                    plate_y_mm=float(data.get("plate_y_mm", 40.0)),
                    thickness_mm=float(data.get("thickness_mm", 2.0)),
                    source_x_mm=float(data.get("source_x_mm", 6.0)),
                    source_y_mm=float(data.get("source_y_mm", 6.0)),
                    source_cx_mm=float(cx) if cx is not None else None,
                    source_cy_mm=float(cy) if cy is not None else None,
                    k_xy_w_mk=float(data.get("k_xy_w_mk", 205.0)),
                    k_z_w_mk=float(kz) if kz is not None else None,
                    h_bottom_w_m2k=float(data.get("h_bottom_w_m2k", 50.0)),
                    bottom_isothermal=bool(data.get("bottom_isothermal", False)),
                    power_w=float(data.get("power_w", 10.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    n_terms=int(data.get("n_terms", 80)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_decap_synth(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_decap_synth

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_decap_synth(
                    z_target_ohm=float(data.get("z_target_ohm", 0.05)),
                    r_vrm_ohm=float(data.get("r_vrm_ohm", 0.005)),
                    l_vrm_nh=float(data.get("l_vrm_nh", 80.0)),
                    c_plane_pf=float(data.get("c_plane_pf", 500.0)),
                    f_min_hz=float(data.get("f_min_hz", 1.0e4)),
                    f_max_hz=float(data.get("f_max_hz", 2.0e8)),
                    max_total_caps=int(data.get("max_total_caps", 40)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_channel_eye(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_channel_eye

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_channel_eye(
                    data_rate_gbps=float(data.get("data_rate_gbps", 10.0)),
                    length_mm=float(data.get("length_mm", 150.0)),
                    loss_db_per_cm_at_5ghz=float(data.get("loss_db_per_cm_at_5ghz", 0.35)),
                    er_nominal=float(data.get("er_nominal", 3.8)),
                    loss_tangent=float(data.get("loss_tangent", 0.008)),
                    tx_amplitude_v=float(data.get("tx_amplitude_v", 0.8)),
                    tx_rise_time_ps=float(data.get("tx_rise_time_ps", 25.0)),
                    tx_ffe_taps=data.get("tx_ffe_taps"),
                    ctle_dc_gain_db=float(data.get("ctle_dc_gain_db", 0.0)),
                    dfe_taps=int(data.get("dfe_taps", 0)),
                    noise_rms_mv=float(data.get("noise_rms_mv", 3.0)),
                    rj_rms_ps=float(data.get("rj_rms_ps", 1.5)),
                    target_ber=float(data.get("target_ber", 1.0e-12)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_busbar_lorentz(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_busbar_lorentz

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                ipk = data.get("i_peak_a")
                resp = run_power_busbar_lorentz(
                    i_peak_a=float(ipk) if ipk is not None else None,
                    i_rms_sym_a=float(data.get("i_rms_sym_a", 5000.0)),
                    r_over_x=float(data.get("r_over_x", 0.1)),
                    bar_thickness_mm=float(data.get("bar_thickness_mm", 3.0)),
                    bar_height_mm=float(data.get("bar_height_mm", 15.0)),
                    spacing_mm=float(data.get("spacing_mm", 10.0)),
                    span_mm=float(data.get("span_mm", 80.0)),
                    support_type=str(data.get("support_type", "fixed_fixed")),
                    fault_duration_ms=float(data.get("fault_duration_ms", 10.0)),
                    mains_freq_hz=float(data.get("mains_freq_hz", 50.0)),
                    temper=str(data.get("temper", "half_hard")),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pcb_vibration(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pcb_vibration

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                ey = data.get("e_y_gpa")
                qval = data.get("damping_q")
                resp = run_power_pcb_vibration(
                    length_x_mm=float(data.get("length_x_mm", 100.0)),
                    width_y_mm=float(data.get("width_y_mm", 80.0)),
                    thickness_mm=float(data.get("thickness_mm", 1.6)),
                    e_x_gpa=float(data.get("e_x_gpa", 22.0)),
                    e_y_gpa=float(ey) if ey is not None else None,
                    nu_xy=float(data.get("nu_xy", 0.14)),
                    density_kg_m3=float(data.get("density_kg_m3", 1900.0)),
                    component_mass_g=float(data.get("component_mass_g", 0.0)),
                    boundary=str(data.get("boundary", "ssss")),
                    psd_g2_hz=float(data.get("psd_g2_hz", 0.04)),
                    damping_q=float(qval) if qval is not None else None,
                    component_length_mm=float(data.get("component_length_mm", 15.0)),
                    component_type=str(data.get("component_type", "bga")),
                    switching_freqs_khz=data.get("switching_freqs_khz"),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_efield_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_efield_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_efield_2d(
                    voltage_v=float(data.get("voltage_v", 500.0)),
                    gap_mm=float(data.get("gap_mm", 0.5)),
                    trace_width_mm=float(data.get("trace_width_mm", 1.0)),
                    copper_thickness_mm=float(data.get("copper_thickness_mm", 0.035)),
                    substrate_thickness_mm=float(data.get("substrate_thickness_mm", 1.6)),
                    er_substrate=float(data.get("er_substrate", 4.4)),
                    soldermask_thickness_mm=float(data.get("soldermask_thickness_mm", 0.025)),
                    er_soldermask=float(data.get("er_soldermask", 3.8)),
                    altitude_m=float(data.get("altitude_m", 0.0)),
                    refinement=int(data.get("refinement", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_dcdc_bode(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_dcdc_bode

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                fc = data.get("target_crossover_khz")
                resp = run_power_dcdc_bode(
                    v_in_v=float(data.get("v_in_v", 12.0)),
                    v_out_v=float(data.get("v_out_v", 3.3)),
                    i_load_a=float(data.get("i_load_a", 3.0)),
                    f_sw_khz=float(data.get("f_sw_khz", 500.0)),
                    l_uh=float(data.get("l_uh", 4.7)),
                    dcr_mohm=float(data.get("dcr_mohm", 20.0)),
                    c_out_uf=float(data.get("c_out_uf", 100.0)),
                    esr_mohm=float(data.get("esr_mohm", 10.0)),
                    control_mode=str(data.get("control_mode", "voltage_mode")),
                    current_sense_gain_ohm=float(data.get("current_sense_gain_ohm", 0.2)),
                    slope_comp_factor=float(data.get("slope_comp_factor", 1.5)),
                    target_crossover_khz=float(fc) if fc is not None else None,
                    target_phase_margin_deg=float(data.get("target_phase_margin_deg", 55.0)),
                    compensator_type=str(data.get("compensator_type", "type3")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_enclosure_thermal(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_enclosure_thermal

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_enclosure_thermal(
                    power_w=float(data.get("power_w", 15.0)),
                    box_x_mm=float(data.get("box_x_mm", 150.0)),
                    box_y_mm=float(data.get("box_y_mm", 100.0)),
                    box_z_mm=float(data.get("box_z_mm", 40.0)),
                    wall_thickness_mm=float(data.get("wall_thickness_mm", 2.0)),
                    wall_material=str(data.get("wall_material", "aluminum")),
                    pcb_area_cm2=float(data.get("pcb_area_cm2", 100.0)),
                    eps_pcb=float(data.get("eps_pcb", 0.85)),
                    eps_wall_in=float(data.get("eps_wall_in", 0.85)),
                    eps_wall_out=float(data.get("eps_wall_out", 0.85)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    ext_air_velocity_m_s=float(data.get("ext_air_velocity_m_s", 0.0)),
                    vent_airflow_cfm=float(data.get("vent_airflow_cfm", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_rf_match(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_rf_match

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_rf_match(
                    r_load_ohm=float(data.get("r_load_ohm", 20.0)),
                    x_load_ohm=float(data.get("x_load_ohm", -15.0)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    freq_mhz=float(data.get("freq_mhz", 2440.0)),
                    q_inductor=float(data.get("q_inductor", 45.0)),
                    q_capacitor=float(data.get("q_capacitor", 200.0)),
                    f_span_ratio=float(data.get("f_span_ratio", 0.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_trace_fuse_1d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_trace_fuse_1d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                nw = data.get("neck_width_mm")
                resp = run_power_trace_fuse_1d(
                    length_mm=float(data.get("length_mm", 20.0)),
                    width_mm=float(data.get("width_mm", 0.5)),
                    neck_width_mm=float(nw) if nw is not None else None,
                    neck_length_mm=float(data.get("neck_length_mm", 4.0)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    current_a=float(data.get("current_a", 20.0)),
                    duration_ms=float(data.get("duration_ms", 10.0)),
                    dt_ms=float(data.get("dt_ms", 0.2)),
                    n_cells=int(data.get("n_cells", 40)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    end_bc=str(data.get("end_bc", "isothermal")),
                    h_sub_w_m2k=float(data.get("h_sub_w_m2k", 25.0)),
                    include_latent_heat=bool(data.get("include_latent_heat", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mixed_mode_sparam(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_mixed_mode

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_mixed_mode(
                    length_mm=float(data.get("length_mm", 100.0)),
                    width_mm=float(data.get("width_mm", 0.15)),
                    spacing_mm=float(data.get("spacing_mm", 0.20)),
                    height_mm=float(data.get("height_mm", 0.12)),
                    er=float(data.get("er", 3.8)),
                    loss_tangent=float(data.get("loss_tangent", 0.01)),
                    skew_ps=float(data.get("skew_ps", 5.0)),
                    z_diff_ohm=float(data.get("z_diff_ohm", 100.0)),
                    f_min_ghz=float(data.get("f_min_ghz", 0.1)),
                    f_max_ghz=float(data.get("f_max_ghz", 20.0)),
                    n_freqs=int(data.get("n_freqs", 50)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_planar_transformer(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_planar_transformer

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_planar_transformer(
                    layer_sequence=data.get("layer_sequence"),
                    turns_per_layer_p=int(data.get("turns_per_layer_p", 2)),
                    turns_per_layer_s=int(data.get("turns_per_layer_s", 2)),
                    copper_thickness_mm=float(data.get("copper_thickness_mm", 0.070)),
                    insulation_thickness_mm=float(data.get("insulation_thickness_mm", 0.15)),
                    winding_width_mm=float(data.get("winding_width_mm", 8.0)),
                    mean_turn_length_mm=float(data.get("mean_turn_length_mm", 45.0)),
                    freq_khz=float(data.get("freq_khz", 250.0)),
                    dv_dt_v_ns=float(data.get("dv_dt_v_ns", 20.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mosfet_soa(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_mosfet_soa

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_mosfet_soa(
                    v_ds_v=float(data.get("v_ds_v", 48.0)),
                    i_d_a=float(data.get("i_d_a", 5.0)),
                    pulse_width_ms=float(data.get("pulse_width_ms", 10.0)),
                    t_case_c=float(data.get("t_case_c", 45.0)),
                    t_j_max_c=float(data.get("t_j_max_c", 150.0)),
                    rds_on_max_ohm=float(data.get("rds_on_max_ohm", 0.020)),
                    i_pkg_max_a=float(data.get("i_pkg_max_a", 80.0)),
                    v_ds_max_v=float(data.get("v_ds_max_v", 100.0)),
                    spirito_alpha_a_per_k=float(data.get("spirito_alpha_a_per_k", 0.02)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_magnetic_shield(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_magnetic_shield

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_magnetic_shield(
                    layers=data.get("layers"),
                    field_type=str(data.get("field_type", "near_magnetic")),
                    distance_mm=float(data.get("distance_mm", 10.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_solder_fatigue(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_solder_fatigue

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_solder_fatigue(
                    pkg_length_mm=float(data.get("pkg_length_mm", 15.0)),
                    pkg_width_mm=float(data.get("pkg_width_mm", 15.0)),
                    solder_standoff_mm=float(data.get("solder_standoff_mm", 0.25)),
                    cte_pcb_ppm_k=float(data.get("cte_pcb_ppm_k", 16.0)),
                    cte_pkg_ppm_k=float(data.get("cte_pkg_ppm_k", 7.0)),
                    t_min_c=float(data.get("t_min_c", -40.0)),
                    t_max_c=float(data.get("t_max_c", 125.0)),
                    cycles_per_day=float(data.get("cycles_per_day", 24.0)),
                    solder_alloy=str(data.get("solder_alloy", "sac305")),
                    target_field_years=float(data.get("target_field_years", 10.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_board_audit(self, body: bytes) -> dict[str, Any]:
        from eprjphys.adapters import load_board
        from eprjphys.demo import demo_board_path
        from eprjphys.services.power_service import run_board_multiphysics_audit_service

        data = self._decode_json_object(body)
        token = str(data.get("board_token") or "").strip()
        if token:
            entry = self.server.board_cache.get(token)
            if entry is None:
                raise BoardTokenNotFoundError(
                    f"Unknown or expired board_token: {token}. Call /api/v1/inspect first."
                )
            board = entry.board
        else:
            board = load_board(demo_board_path())

        with self.server.solve_semaphore:
            try:
                resp = run_board_multiphysics_audit_service(
                    board,
                    device_powers_w=data.get("device_powers_w"),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    dx_mm=float(data.get("dx_mm", 1.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_touchstone_validate(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_touchstone_validate

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_touchstone_validate(
                    touchstone_text=data.get("touchstone_text"),
                    n_lines=int(data.get("n_lines", 2)),
                    length_mm=float(data.get("length_mm", 50.0)),
                    fmt=str(data.get("fmt", "RI")),
                    n_freqs=int(data.get("n_freqs", 24)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_tline_fvm_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_tline_fvm_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_tline_fvm_2d(
                    topology=str(data.get("topology", "microstrip")),
                    width_mm=float(data.get("width_mm", 0.35)),
                    height_mm=float(data.get("height_mm", 0.2)),
                    height_top_mm=(
                        float(data["height_top_mm"])
                        if data.get("height_top_mm") is not None
                        else None
                    ),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    spacing_mm=float(data.get("spacing_mm", 0.25)),
                    er=float(data.get("er", 4.2)),
                    soldermask_thickness_mm=float(data.get("soldermask_thickness_mm", 0.0)),
                    er_soldermask=float(data.get("er_soldermask", 3.8)),
                    refinement=int(data.get("refinement", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_bms_thermal(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_bms_thermal

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_bms_thermal(
                    n_parallel=int(data.get("n_parallel", 4)),
                    total_current_a=float(data.get("total_current_a", 80.0)),
                    topology=str(data.get("topology", "c_config")),
                    r_cell_mohm=float(data.get("r_cell_mohm", 15.0)),
                    r_bus_mohm=float(data.get("r_bus_mohm", 0.5)),
                    r_th_cell_k_w=float(data.get("r_th_cell_k_w", 8.0)),
                    r_th_neighbor_k_w=float(data.get("r_th_neighbor_k_w", 25.0)),
                    t_ambient_c=float(data.get("t_ambient_c", 25.0)),
                    ea_r_k=float(data.get("ea_r_k", 1800.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_led_thermal(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_led_thermal

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_led_thermal(
                    i_drive_a=float(data.get("i_drive_a", 0.7)),
                    vf_ref_v=float(data.get("vf_ref_v", 3.0)),
                    dvf_dt_mv_k=float(data.get("dvf_dt_mv_k", -2.0)),
                    rs_ohm=float(data.get("rs_ohm", 0.35)),
                    eta_wpe_ref=float(data.get("eta_wpe_ref", 0.45)),
                    droop_k=float(data.get("droop_k", 0.18)),
                    thermal_droop_k_inv=float(data.get("thermal_droop_k_inv", 0.0022)),
                    r_th_jc_k_w=float(data.get("r_th_jc_k_w", 4.0)),
                    r_th_cs_k_w=float(data.get("r_th_cs_k_w", 1.5)),
                    r_th_sa_k_w=float(data.get("r_th_sa_k_w", 6.0)),
                    t_ambient_c=float(data.get("t_ambient_c", 25.0)),
                    tj_max_c=float(data.get("tj_max_c", 125.0)),
                    n_series=int(data.get("n_series", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_cable_shield(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_cable_shield

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_cable_shield(
                    shield_type=str(data.get("shield_type", "braid_85pct")),
                    outer_radius_mm=float(data.get("outer_radius_mm", 3.0)),
                    thickness_mm=float(data.get("thickness_mm", 0.12)),
                    length_m=float(data.get("length_m", 1.0)),
                    pigtail_length_mm=float(data.get("pigtail_length_mm", 0.0)),
                    custom_mt_nh_m=(
                        float(data["custom_mt_nh_m"])
                        if data.get("custom_mt_nh_m") is not None
                        else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ldo_psrr(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_ldo_psrr

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_ldo_psrr(
                    v_in_v=float(data.get("v_in_v", 5.0)),
                    v_out_v=float(data.get("v_out_v", 3.3)),
                    i_out_a=float(data.get("i_out_a", 0.5)),
                    i_q_ma=float(data.get("i_q_ma", 1.5)),
                    v_dropout_v=float(data.get("v_dropout_v", 0.35)),
                    v_ripple_in_mv_pp=float(data.get("v_ripple_in_mv_pp", 100.0)),
                    f_ripple_hz=float(data.get("f_ripple_hz", 500.0e3)),
                    psrr_dc_db=float(data.get("psrr_dc_db", 70.0)),
                    f_psrr_pole_hz=float(data.get("f_psrr_pole_hz", 10.0e3)),
                    c_out_uf=float(data.get("c_out_uf", 10.0)),
                    esr_mohm=float(data.get("esr_mohm", 20.0)),
                    esl_nh=float(data.get("esl_nh", 1.0)),
                    r_th_ja_k_w=float(data.get("r_th_ja_k_w", 45.0)),
                    t_ambient_c=float(data.get("t_ambient_c", 25.0)),
                    tj_max_c=float(data.get("tj_max_c", 125.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_crystal_margin(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_crystal_margin

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_crystal_margin(
                    freq_mhz=float(data.get("freq_mhz", 24.0)),
                    r_m_ohm=float(data.get("r_m_ohm", 40.0)),
                    c_m_ff=float(data.get("c_m_ff", 12.0)),
                    c_0_pf=float(data.get("c_0_pf", 3.5)),
                    c_load_pf=float(data.get("c_load_pf", 12.0)),
                    c_1_pf=float(data.get("c_1_pf", 18.0)),
                    c_2_pf=float(data.get("c_2_pf", 18.0)),
                    c_stray_pf=float(data.get("c_stray_pf", 3.0)),
                    gm_ms=float(data.get("gm_ms", 10.0)),
                    r_ext_ohm=float(data.get("r_ext_ohm", 0.0)),
                    v_osc_pp_v=float(data.get("v_osc_pp_v", 1.2)),
                    dl_max_uw=float(data.get("dl_max_uw", 100.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ntc_budget(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_ntc_budget

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_ntc_budget(
                    r25_ohm=float(data.get("r25_ohm", 10000.0)),
                    beta_k=float(data.get("beta_k", 3950.0)),
                    r_pullup_ohm=float(data.get("r_pullup_ohm", 10000.0)),
                    v_supply_v=float(data.get("v_supply_v", 3.3)),
                    adc_bits=int(data.get("adc_bits", 12)),
                    adc_inl_lsb=float(data.get("adc_inl_lsb", 1.5)),
                    r_tol_pct=float(data.get("r_tol_pct", 1.0)),
                    beta_tol_pct=float(data.get("beta_tol_pct", 1.0)),
                    r_pullup_tol_pct=float(data.get("r_pullup_tol_pct", 0.1)),
                    dissipation_mw_k=float(data.get("dissipation_mw_k", 2.0)),
                    t_min_c=float(data.get("t_min_c", -20.0)),
                    t_max_c=float(data.get("t_max_c", 105.0)),
                    t_mid_c=float(data.get("t_mid_c", 25.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_shunt_kelvin(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_shunt_kelvin

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_shunt_kelvin(
                    r_shunt_mohm=float(data.get("r_shunt_mohm", 2.0)),
                    i_nom_a=float(data.get("i_nom_a", 30.0)),
                    tcr_ppm_k=float(data.get("tcr_ppm_k", 50.0)),
                    alloy=str(data.get("alloy", "manganin")),
                    r_th_ja_k_w=float(data.get("r_th_ja_k_w", 35.0)),
                    t_ambient_c=float(data.get("t_ambient_c", 25.0)),
                    delta_t_pads_k=float(data.get("delta_t_pads_k", 3.0)),
                    copper_oz=float(data.get("copper_oz", 1.0)),
                    pad_shared_squares=float(data.get("pad_shared_squares", 0.35)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_gate_ringing(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_gate_ringing

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_gate_ringing(
                    v_drv_v=float(data.get("v_drv_v", 12.0)),
                    v_gs_max_v=float(data.get("v_gs_max_v", 20.0)),
                    v_gs_th_v=float(data.get("v_gs_th_v", 2.5)),
                    l_gate_nh=float(data.get("l_gate_nh", 15.0)),
                    r_g_ext_ohm=float(data.get("r_g_ext_ohm", 2.2)),
                    r_g_int_ohm=float(data.get("r_g_int_ohm", 1.5)),
                    c_iss_nf=float(data.get("c_iss_nf", 2.5)),
                    c_gd_pf=float(data.get("c_gd_pf", 150.0)),
                    dv_dt_v_ns=float(data.get("dv_dt_v_ns", 10.0)),
                    r_g_off_ohm=float(data.get("r_g_off_ohm", 4.7)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_flyback_snubber(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_flyback_snubber

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_flyback_snubber(
                    v_in_max_v=float(data.get("v_in_max_v", 375.0)),
                    v_out_v=float(data.get("v_out_v", 12.0)),
                    v_diode_f_v=float(data.get("v_diode_f_v", 0.6)),
                    turns_ratio_np_ns=float(data.get("turns_ratio_np_ns", 8.0)),
                    i_pk_a=float(data.get("i_pk_a", 3.5)),
                    l_leak_uh=float(data.get("l_leak_uh", 18.0)),
                    f_sw_khz=float(data.get("f_sw_khz", 65.0)),
                    v_clamp_v=float(data.get("v_clamp_v", 150.0)),
                    ripple_pct=float(data.get("ripple_pct", 10.0)),
                    v_ds_rating_v=float(data.get("v_ds_rating_v", 650.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_bus_stub_reflection(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_bus_stub_reflection

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_bus_stub_reflection(
                    protocol=str(data.get("protocol", "can_fd")),
                    bitrate_mbps=float(data.get("bitrate_mbps", 2.0)),
                    trunk_length_m=float(data.get("trunk_length_m", 20.0)),
                    z0_ohm=float(data.get("z0_ohm", 120.0)),
                    n_drops=int(data.get("n_drops", 6)),
                    stub_length_m=float(data.get("stub_length_m", 0.3)),
                    r_term_left_ohm=float(data.get("r_term_left_ohm", 120.0)),
                    r_term_right_ohm=float(data.get("r_term_right_ohm", 120.0)),
                    rise_time_ns=float(data.get("rise_time_ns", 20.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_patch_antenna(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_patch_antenna

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_patch_antenna(
                    freq_ghz=float(data.get("freq_ghz", 2.45)),
                    er=float(data.get("er", 4.4)),
                    tan_d=float(data.get("tan_d", 0.02)),
                    h_mm=float(data.get("h_mm", 1.6)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    delta_t_c=float(data.get("delta_t_c", 40.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_wilkinson_divider(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_wilkinson_divider

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_wilkinson_divider(
                    freq_ghz=float(data.get("freq_ghz", 2.45)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    alpha_db_per_m=float(data.get("alpha_db_per_m", 0.0)),
                    p_in_w=float(data.get("p_in_w", 10.0)),
                    r_th_iso_k_w=float(data.get("r_th_iso_k_w", 120.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_adc_settling(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_adc_settling

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_adc_settling(
                    adc_bits=int(data.get("adc_bits", 16)),
                    v_ref_v=float(data.get("v_ref_v", 3.3)),
                    t_acq_ns=float(data.get("t_acq_ns", 400.0)),
                    c_sh_pf=float(data.get("c_sh_pf", 30.0)),
                    r_sw_ohm=float(data.get("r_sw_ohm", 40.0)),
                    r_filt_ohm=float(data.get("r_filt_ohm", 22.0)),
                    c_filt_pf=float(data.get("c_filt_pf", 680.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_via_stub(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_via_stub

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_via_stub(
                    board_thickness_mm=float(data.get("board_thickness_mm", 1.6)),
                    active_depth_mm=float(data.get("active_depth_mm", 0.4)),
                    backdrill_remaining_mm=float(data.get("backdrill_remaining_mm", 0.2)),
                    er=float(data.get("er", 4.0)),
                    tan_d=float(data.get("tan_d", 0.015)),
                    nyquist_ghz=float(data.get("nyquist_ghz", 14.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_branchline_90(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_branchline_90

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_branchline_90(
                    freq_ghz=float(data.get("freq_ghz", 2.45)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    alpha_db_per_m=float(data.get("alpha_db_per_m", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_poe_magnetics(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_poe_magnetics

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_poe_magnetics(
                    poe_class=str(data.get("poe_class", "at_30w")),
                    v_pse_v=float(data.get("v_pse_v", 50.0)),
                    cable_loop_ohm=float(data.get("cable_loop_ohm", 12.5)),
                    unbalance_pct=float(data.get("unbalance_pct", 5.0)),
                    bridge_type=str(data.get("bridge_type", "diode")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pfc_bulk(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pfc_bulk

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_pfc_bulk(
                    p_out_w=float(data.get("p_out_w", 300.0)),
                    v_ac_rms_v=float(data.get("v_ac_rms_v", 115.0)),
                    v_bus_v=float(data.get("v_bus_v", 400.0)),
                    v_bus_min_v=float(data.get("v_bus_min_v", 300.0)),
                    c_bulk_uf=float(data.get("c_bulk_uf", 220.0)),
                    esr_mohm=float(data.get("esr_mohm", 350.0)),
                    t_ambient_c=float(data.get("t_ambient_c", 45.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_opamp_cload(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_opamp_cload

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_opamp_cload(
                    gbw_mhz=float(data.get("gbw_mhz", 10.0)),
                    a_dc_db=float(data.get("a_dc_db", 100.0)),
                    open_loop_pm_deg=float(data.get("open_loop_pm_deg", 65.0)),
                    noise_gain=float(data.get("noise_gain", 1.0)),
                    r_out_ohm=float(data.get("r_out_ohm", 50.0)),
                    c_load_pf=float(data.get("c_load_pf", 1000.0)),
                    r_iso_ohm=float(data.get("r_iso_ohm", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_usb_pd_thermal(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_usb_pd_thermal

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_usb_pd_thermal(
                    v_source_v=float(data.get("v_source_v", 20.0)),
                    i_load_a=float(data.get("i_load_a", 5.0)),
                    n_vbus_pins=int(data.get("n_vbus_pins", 4)),
                    degraded_pin_factor=float(data.get("degraded_pin_factor", 1.0)),
                    trace_width_mm=float(data.get("trace_width_mm", 2.5)),
                    copper_oz=float(data.get("copper_oz", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_rogowski_coil(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_rogowski_coil

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_rogowski_coil(
                    n_turns=int(data.get("n_turns", 40)),
                    r_in_mm=float(data.get("r_in_mm", 6.0)),
                    r_out_mm=float(data.get("r_out_mm", 14.0)),
                    pcb_thickness_mm=float(data.get("pcb_thickness_mm", 1.6)),
                    f_test_khz=float(data.get("f_test_khz", 50.0)),
                    i_rms_a=float(data.get("i_rms_a", 100.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_fuse_coordination(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_fuse_coordination

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_fuse_coordination(
                    v_pack_v=float(data.get("v_pack_v", 48.0)),
                    r_fault_mohm=float(data.get("r_fault_mohm", 80.0)),
                    fuse_rated_a=float(data.get("fuse_rated_a", 15.0)),
                    fuse_i2t_melt_a2s=float(data.get("fuse_i2t_melt_a2s", 35.0)),
                    fuse_i2t_clear_a2s=float(data.get("fuse_i2t_clear_a2s", 95.0)),
                    trace_width_mm=float(data.get("trace_width_mm", 2.0)),
                    copper_oz=float(data.get("copper_oz", 1.0)),
                    upstream_i2t_melt_a2s=(
                        float(data["upstream_i2t_melt_a2s"])
                        if data.get("upstream_i2t_melt_a2s") is not None
                        else None
                    ),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mlcc_acoustic(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_mlcc_acoustic

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_mlcc_acoustic(
                    dielectric=str(data.get("dielectric", "x7r")),
                    v_ripple_pp_v=float(data.get("v_ripple_pp_v", 2.0)),
                    f_ripple_khz=float(data.get("f_ripple_khz", 4.0)),
                    board_length_mm=float(data.get("board_length_mm", 100.0)),
                    board_width_mm=float(data.get("board_width_mm", 80.0)),
                    mirrored_pair=bool(data.get("mirrored_pair", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_2d_pde(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_2d_pde

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_2d_pde(
                    length_x_mm=float(data.get("length_x_mm", 80.0)),
                    width_y_mm=float(data.get("width_y_mm", 60.0)),
                    k_x_w_mk=float(data.get("k_x_w_mk", 25.0)),
                    k_y_w_mk=float(data.get("k_y_w_mk", 25.0)),
                    power_w=float(data.get("power_w", 4.0)),
                    t_end_s=float(data.get("t_end_s", 30.0)),
                    n_steps=int(data.get("n_steps", 40)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_coupled_filter(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_coupled_filter

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_coupled_filter(
                    f0_ghz=float(data.get("f0_ghz", 2.45)),
                    fbw=float(data.get("fbw", 0.10)),
                    order=int(data.get("order", 3)),
                    ripple_db=float(data.get("ripple_db", 0.1)),
                    alpha_db_per_m=float(data.get("alpha_db_per_m", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_buck_ripple(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_buck_ripple

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_buck_ripple(
                    v_in_v=float(data.get("v_in_v", 12.0)),
                    v_out_v=float(data.get("v_out_v", 3.3)),
                    delta_i_step_a=float(data.get("delta_i_step_a", 2.5)),
                    f_sw_khz=float(data.get("f_sw_khz", 500.0)),
                    l_uh=float(data.get("l_uh", 4.7)),
                    c_out_uf=float(data.get("c_out_uf", 44.0)),
                    esr_mohm=float(data.get("esr_mohm", 8.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_enclosure_slot_se(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_enclosure_slot_se

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_enclosure_slot_se(
                    enclosure_x_mm=float(data.get("enclosure_x_mm", 200.0)),
                    enclosure_y_mm=float(data.get("enclosure_y_mm", 150.0)),
                    enclosure_z_mm=float(data.get("enclosure_z_mm", 60.0)),
                    slot_length_mm=float(data.get("slot_length_mm", 30.0)),
                    wall_thickness_mm=float(data.get("wall_thickness_mm", 1.5)),
                    n_apertures=int(data.get("n_apertures", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_via_array(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_via_array

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_via_array(
                    pad_x_mm=float(data.get("pad_x_mm", 5.0)),
                    pad_y_mm=float(data.get("pad_y_mm", 5.0)),
                    via_grid_n=int(data.get("via_grid_n", 4)),
                    fill_type=str(data.get("fill_type", "air")),
                    solder_void_pct=float(data.get("solder_void_pct", 15.0)),
                    power_w=float(data.get("power_w", 3.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ddr_flyby(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ddr_flyby

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_ddr_flyby(
                    data_rate_mtps=float(data.get("data_rate_mtps", 3200.0)),
                    vddq_v=float(data.get("vddq_v", 1.2)),
                    n_chips=int(data.get("n_chips", 4)),
                    chip_pitch_mm=float(data.get("chip_pitch_mm", 14.0)),
                    c_pin_pf=float(data.get("c_pin_pf", 1.2)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_tvs_surge_8_20(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_tvs_surge_8_20

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_tvs_surge_8_20(
                    v_oc_kv=float(data.get("v_oc_kv", 2.0)),
                    r_gen_ohm=float(data.get("r_gen_ohm", 2.0)),
                    v_br_v=float(data.get("v_br_v", 28.0)),
                    r_series_ohm=float(data.get("r_series_ohm", 2.2)),
                    p_ppm_10_1000_w=float(data.get("p_ppm_10_1000_w", 600.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_inverter_3ph(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_inverter_3ph

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_inverter_3ph(
                    v_bus_v=float(data.get("v_bus_v", 48.0)),
                    i_phase_rms_a=float(data.get("i_phase_rms_a", 25.0)),
                    f_pwm_khz=float(data.get("f_pwm_khz", 20.0)),
                    rds_on_25c_mohm=float(data.get("rds_on_25c_mohm", 4.5)),
                    t_ambient_c=float(data.get("t_ambient_c", 40.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_coaxial_via(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_coaxial_via

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_coaxial_via(
                    drill_mil=float(data.get("drill_mil", 10.0)),
                    antipad_mil=float(data.get("antipad_mil", 28.0)),
                    board_thickness_mm=float(data.get("board_thickness_mm", 1.6)),
                    er=float(data.get("er", 3.8)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_class_d_filter(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_class_d_filter

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_class_d_filter(
                    v_bus_v=float(data.get("v_bus_v", 24.0)),
                    f_pwm_khz=float(data.get("f_pwm_khz", 400.0)),
                    inductance_uh=float(data.get("inductance_uh", 10.0)),
                    capacitance_uf=float(data.get("capacitance_uf", 0.68)),
                    r_load_ohm=float(data.get("r_load_ohm", 4.0)),
                    mod_scheme=str(data.get("mod_scheme", "bd")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_solar_string(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_solar_string

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_solar_string(
                    i_sc_a=float(data.get("i_sc_a", 9.5)),
                    v_oc_v=float(data.get("v_oc_v", 40.0)),
                    irradiance_w_m2=float(data.get("irradiance_w_m2", 1000.0)),
                    t_cell_c=float(data.get("t_cell_c", 45.0)),
                    shaded_fraction=float(data.get("shaded_fraction", 0.8)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_rat_race_180(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_rat_race

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_rat_race(
                    freq_ghz=float(data.get("freq_ghz", 2.45)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    alpha_db_per_m=float(data.get("alpha_db_per_m", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_llc_fha(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_llc_fha

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_llc_fha(
                    v_in_v=float(data.get("v_in_v", 400.0)),
                    v_out_v=float(data.get("v_out_v", 48.0)),
                    p_out_w=float(data.get("p_out_w", 500.0)),
                    f_sw_khz=float(data.get("f_sw_khz", 100.0)),
                    l_r_uh=float(data.get("l_r_uh", 35.0)),
                    l_m_uh=float(data.get("l_m_uh", 175.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_wpt_coils(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_wpt_coils

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_wpt_coils(
                    v_tx_rms_v=float(data.get("v_tx_rms_v", 24.0)),
                    freq_khz=float(data.get("freq_khz", 100.0)),
                    coupling_k=float(data.get("coupling_k", 0.25)),
                    r_load_ohm=float(data.get("r_load_ohm", 8.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_rtd_pt100(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_rtd_pt100

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_rtd_pt100(
                    r0_ohm=float(data.get("r0_ohm", 100.0)),
                    temp_c=float(data.get("temp_c", 100.0)),
                    wiring=str(data.get("wiring", "3wire")),
                    r_lead_ohm=float(data.get("r_lead_ohm", 0.5)),
                    i_exc_ma=float(data.get("i_exc_ma", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermocouple_cjc(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermocouple_cjc

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermocouple_cjc(
                    tc_type=str(data.get("tc_type", "K")),
                    t_hot_c=float(data.get("t_hot_c", 250.0)),
                    t_cj_c=float(data.get("t_cj_c", 25.0)),
                    cjc_err_c=float(data.get("cjc_err_c", 0.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_bga_ir_em(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_bga_ir_em

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_bga_ir_em(
                    n_balls=int(data.get("n_balls", 16)),
                    n_crowded=int(data.get("n_crowded", 4)),
                    crowd_factor=float(data.get("crowd_factor", 1.6)),
                    i_total_a=float(data.get("i_total_a", 12.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_stepper_chopper(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_stepper_chopper

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_stepper_chopper(
                    v_bus_v=float(data.get("v_bus_v", 24.0)),
                    i_target_a=float(data.get("i_target_a", 1.5)),
                    f_chop_khz=float(data.get("f_chop_khz", 32.0)),
                    decay_mode=str(data.get("decay_mode", "mixed")),
                    rpm_target=float(data.get("rpm_target", 600.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_tvs_cap_eye(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_tvs_eye

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_tvs_eye(
                    data_rate_gbps=float(data.get("data_rate_gbps", 10.0)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    c_tvs_pf=float(data.get("c_tvs_pf", 0.35)),
                    rise_time_ps=float(data.get("rise_time_ps", 35.0)),
                    il_budget_db=float(data.get("il_budget_db", 0.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_flex_bend(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_flex_bend

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_flex_bend(
                    bend_radius_mm=float(data.get("bend_radius_mm", 2.0)),
                    total_thickness_mm=float(data.get("total_thickness_mm", 0.15)),
                    cu_thickness_um=float(data.get("cu_thickness_um", 18.0)),
                    foil_type=str(data.get("foil_type", "ra")),
                    mode=str(data.get("mode", "dynamic")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_multicond_fvm_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_multicond_fvm_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_multicond_fvm_2d(
                    n_conductors=int(data.get("n_conductors", 3)),
                    topology=str(data.get("topology", "stripline")),
                    width_mm=float(data.get("width_mm", 0.2)),
                    spacing_mm=float(data.get("spacing_mm", 0.2)),
                    er=float(data.get("er", 4.2)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pdn_cavity_eigen(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_pdn_cavity_eigen

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_pdn_cavity_eigen(
                    length_x_mm=float(data.get("length_x_mm", 100.0)),
                    width_y_mm=float(data.get("width_y_mm", 60.0)),
                    er=float(data.get("er", 4.2)),
                    n_modes=int(data.get("n_modes", 5)),
                    with_center_vias=bool(data.get("with_center_vias", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_electrothermal_2d_fvm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_electrothermal_2d_fvm

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_electrothermal_2d_fvm(
                    geometry=str(data.get("geometry", "neck")),
                    current_a=float(data.get("current_a", 5.0)),
                    width_mm=float(data.get("width_mm", 4.0)),
                    neck_width_mm=float(data.get("neck_width_mm", 1.6)),
                    cu_thickness_um=float(data.get("cu_thickness_um", 35.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_3d_axi(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_3d_axi

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_3d_axi(
                    die_radius_mm=float(data.get("die_radius_mm", 2.0)),
                    board_radius_mm=float(data.get("board_radius_mm", 20.0)),
                    power_w=float(data.get("power_w", 5.0)),
                    has_thermal_via=bool(data.get("has_thermal_via", True)),
                    t_end_s=float(data.get("t_end_s", 30.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mna_pdn_transient(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_mna_pdn_transient

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_mna_pdn_transient(
                    v_nom_v=float(data.get("v_nom_v", 1.0)),
                    c_bulk_uf=float(data.get("c_bulk_uf", 220.0)),
                    c_dec_uf=float(data.get("c_dec_uf", 22.0)),
                    i_step_a=float(data.get("i_step_a", 8.0)),
                    l_plane_nh=float(data.get("l_plane_nh", 1.2)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_eddy_skin_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_eddy_skin_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_eddy_skin_2d(
                    width_mm=float(data.get("width_mm", 0.5)),
                    thickness_um=float(data.get("thickness_um", 70.0)),
                    gap_mm=float(data.get("gap_mm", 0.25)),
                    freq_khz=float(data.get("freq_khz", 5000.0)),
                    mode=str(data.get("mode", "opposite")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_peec_3d_inductance(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_peec_3d_inductance

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_peec_3d_inductance(
                    n_bars=int(data.get("n_bars", 4)),
                    length_mm=float(data.get("length_mm", 25.0)),
                    width_mm=float(data.get("width_mm", 1.0)),
                    pitch_mm=float(data.get("pitch_mm", 2.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_stress_2d_fem(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_stress_2d_fem

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_stress_2d_fem(
                    length_mm=float(data.get("length_mm", 12.0)),
                    h_fr4_mm=float(data.get("h_fr4_mm", 0.8)),
                    h_cu_mm=float(data.get("h_cu_mm", 0.1)),
                    delta_t_c=float(data.get("delta_t_c", 100.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_fdtd_1d_tdr(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_fdtd_tdr

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_fdtd_tdr(
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    z_disc_ohm=float(data.get("z_disc_ohm", 35.0)),
                    er_eff=float(data.get("er_eff", 3.2)),
                    load_type=str(data.get("load_type", "matched")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_hv_creepage_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_hv_creepage_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_hv_creepage_2d(
                    voltage_v=float(data.get("voltage_v", 1000.0)),
                    gap_mm=float(data.get("gap_mm", 1.0)),
                    mask_thickness_um=float(data.get("mask_thickness_um", 0.0)),
                    er_substrate=float(data.get("er_substrate", 4.2)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_rectifier_periodic(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_rectifier_periodic

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_rectifier_periodic(
                    v_ac_rms_v=float(data.get("v_ac_rms_v", 12.0)),
                    topology=str(data.get("topology", "bridge")),
                    c_out_uf=float(data.get("c_out_uf", 1000.0)),
                    r_load_ohm=float(data.get("r_load_ohm", 20.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_bessel_skin(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_bessel_skin

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_bessel_skin(
                    radius_mm=float(data.get("radius_mm", 0.25)),
                    freq_mhz=float(data.get("freq_mhz", 500.0)),
                    mu_r=float(data.get("mu_r", 1.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_krylov_thermal_rom(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_krylov_thermal_rom

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_krylov_thermal_rom(
                    nx=int(data.get("nx", 20)),
                    ny=int(data.get("ny", 20)),
                    power_w=float(data.get("power_w", 4.0)),
                    rom_order=int(data.get("rom_order", 10)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_board_stackup_pde(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_board_stackup_pde

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_board_stackup_pde(
                    board_x_mm=float(data.get("board_x_mm", 100.0)),
                    board_y_mm=float(data.get("board_y_mm", 60.0)),
                    er=float(data.get("er", 4.2)),
                    n_conductors=int(data.get("n_conductors", 3)),
                    stitch_via_count=int(data.get("stitch_via_count", 3)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_lhs_si_yield(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_lhs_si_yield

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_lhs_si_yield(
                    topology=str(data.get("topology", "microstrip")),
                    z_target_ohm=float(data.get("z_target_ohm", 50.0)),
                    width_mm=float(data.get("width_mm", 0.35)),
                    height_mm=float(data.get("height_mm", 0.2)),
                    er=float(data.get("er", 4.2)),
                    n_samples=int(data.get("n_samples", 400)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_redheffer_cascade(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_redheffer_cascade

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_redheffer_cascade(
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    len1_mm=float(data.get("len1_mm", 40.0)),
                    len2_mm=float(data.get("len2_mm", 40.0)),
                    c_via_pf=float(data.get("c_via_pf", 0.3)),
                    l_pkg_nh=float(data.get("l_pkg_nh", 0.5)),
                    f_max_ghz=float(data.get("f_max_ghz", 20.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mag_gap_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_mag_gap_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_mag_gap_2d(
                    pole_width_mm=float(data.get("pole_width_mm", 8.0)),
                    gap_mm=float(data.get("gap_mm", 1.0)),
                    window_height_mm=float(data.get("window_height_mm", 12.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_serdes_eq_ber(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_serdes_eq_ber

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_serdes_eq_ber(
                    data_rate_gbps=float(data.get("data_rate_gbps", 28.0)),
                    il_nyq_db=float(data.get("il_nyq_db", 14.0)),
                    ctle_boost_db=float(data.get("ctle_boost_db", 6.0)),
                    dfe_taps=int(data.get("dfe_taps", 2)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_gan_commutation(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_gan_commutation

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_gan_commutation(
                    v_bus_v=float(data.get("v_bus_v", 400.0)),
                    i_load_a=float(data.get("i_load_a", 15.0)),
                    l_loop_nh=float(data.get("l_loop_nh", 8.0)),
                    t_fall_ns=float(data.get("t_fall_ns", 4.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_homog_3d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_homog_3d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_homog_3d(
                    pitch_mm=float(data.get("pitch_mm", 1.0)),
                    cu_plane_fraction=float(data.get("cu_plane_fraction", 0.08)),
                    via_radius_mm=float(data.get("via_radius_mm", 0.15)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pwm_emi_spectrum(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pwm_emi_spectrum

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_pwm_emi_spectrum(
                    v_bus_v=float(data.get("v_bus_v", 48.0)),
                    f_sw_khz=float(data.get("f_sw_khz", 200.0)),
                    duty=float(data.get("duty", 0.5)),
                    t_rise_ns=float(data.get("t_rise_ns", 10.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_siw_waveguide(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_siw_waveguide

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_siw_waveguide(
                    width_siw_mm=float(data.get("width_siw_mm", 12.0)),
                    height_mm=float(data.get("height_mm", 0.5)),
                    er=float(data.get("er", 3.55)),
                    freq_ghz=float(data.get("freq_ghz", 12.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_moisture_caf(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_moisture_caf

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_moisture_caf(
                    thickness_mm=float(data.get("thickness_mm", 1.6)),
                    exposure_hours=float(data.get("exposure_hours", 168.0)),
                    temp_c=float(data.get("temp_c", 85.0)),
                    rh_pct=float(data.get("rh_pct", 85.0)),
                    bias_v=float(data.get("bias_v", 12.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_battery_2rc_ecm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_battery_2rc_ecm

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_battery_2rc_ecm(
                    capacity_ah=float(data.get("capacity_ah", 3.0)),
                    soc_init=float(data.get("soc_init", 0.8)),
                    i_pulse_a=float(data.get("i_pulse_a", 9.0)),
                    t_pulse_s=float(data.get("t_pulse_s", 120.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_enclosure_radiosity(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_enclosure_radiosity

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_enclosure_radiosity(
                    plate_x_mm=float(data.get("plate_x_mm", 100.0)),
                    plate_y_mm=float(data.get("plate_y_mm", 80.0)),
                    gap_z_mm=float(data.get("gap_z_mm", 15.0)),
                    t_pcb_c=float(data.get("t_pcb_c", 85.0)),
                    t_lid_c=float(data.get("t_lid_c", 35.0)),
                    t_wall_c=float(data.get("t_wall_c", 40.0)),
                    eps_pcb=float(data.get("eps_pcb", 0.90)),
                    eps_lid=float(data.get("eps_lid", 0.25)),
                    eps_wall=float(data.get("eps_wall", 0.35)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_cmos_runaway(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_cmos_runaway

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_cmos_runaway(
                    v_dd_v=float(data.get("v_dd_v", 0.9)),
                    f_clk_ghz=float(data.get("f_clk_ghz", 1.8)),
                    c_eff_nf=float(data.get("c_eff_nf", 3.0)),
                    p_leak_ref_w=float(data.get("p_leak_ref_w", 1.2)),
                    t_ambient_c=float(data.get("t_ambient_c", 45.0)),
                    r_th_ja_k_w=float(data.get("r_th_ja_k_w", 2.5)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_meander_delay(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_meander_delay

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_meander_delay(
                    leg_length_mm=float(data.get("leg_length_mm", 8.0)),
                    n_legs=int(data.get("n_legs", 8)),
                    spacing_mm=float(data.get("spacing_mm", 0.25)),
                    dielectric_h_mm=float(data.get("dielectric_h_mm", 0.2)),
                    er_eff=float(data.get("er_eff", 3.5)),
                    rise_time_ps=float(data.get("rise_time_ps", 80.0)),
                    z0_ohm=float(data.get("z0_ohm", 50.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_soldermask_fvm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_soldermask_fvm

        data = self._decode_json_object(body)
        raw_target = data.get("target_z0_ohm")
        with self.server.solve_semaphore:
            try:
                resp = run_signal_soldermask_fvm(
                    topology=str(data.get("topology", "microstrip")),
                    width_mm=float(data.get("width_mm", 0.35)),
                    height_mm=float(data.get("height_mm", 0.20)),
                    thickness_mm=float(data.get("thickness_mm", 0.035)),
                    spacing_mm=float(data.get("spacing_mm", 0.25)),
                    er_substrate=float(data.get("er_substrate", 4.2)),
                    soldermask_thickness_mm=float(data.get("soldermask_thickness_mm", 0.025)),
                    er_soldermask=float(data.get("er_soldermask", 3.8)),
                    target_z0_ohm=None if raw_target in (None, "") else float(raw_target),
                    refinement=int(data.get("refinement", 1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_board_via_fix(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_board_via_fix

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_board_via_fix(
                    n_vias=int(data.get("n_vias", 2)),
                    drill_mm=float(data.get("drill_mm", 0.25)),
                    plating_um=float(data.get("plating_um", 20.0)),
                    board_thickness_mm=float(data.get("board_thickness_mm", 1.6)),
                    current_a=float(data.get("current_a", 4.0)),
                    power_thermal_w=float(data.get("power_thermal_w", 1.5)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    add_vias_delta=int(data.get("add_vias_delta", 4)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_3d_transient(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_3d_transient

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_3d_transient(
                    power_w=float(data.get("power_w", 4.0)),
                    tim_thickness_mm=float(data.get("tim_thickness_mm", 0.25)),
                    k_tim=float(data.get("k_tim", 3.0)),
                    duration_s=float(data.get("duration_s", 5.0)),
                    h_bot_w_m2k=float(data.get("h_bot_w_m2k", 450.0)),
                    nx=int(data.get("nx", 8)),
                    ny=int(data.get("ny", 8)),
                    n_steps=int(data.get("n_steps", 25)),
                    uniform_1d_check=bool(data.get("uniform_1d_check", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ac_proximity_fvm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ac_proximity_fvm

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_ac_proximity_fvm(
                    width_mm=float(data.get("width_mm", 0.50)),
                    thickness_mm=float(data.get("thickness_mm", 0.070)),
                    spacing_mm=float(data.get("spacing_mm", 0.25)),
                    freq_mhz=float(data.get("freq_mhz", 1.0)),
                    mode=str(data.get("mode", "anti_phase")),
                    nx=int(data.get("nx", 8)),
                    ny=int(data.get("ny", 4)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ibis_lossy_eye(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_ibis_lossy_eye

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_ibis_lossy_eye(
                    v_dd_v=float(data.get("v_dd_v", 1.8)),
                    line_length_mm=float(data.get("line_length_mm", 150.0)),
                    data_rate_gbps=float(data.get("data_rate_gbps", 4.0)),
                    r_term_ohm=float(data.get("r_term_ohm", 50.0)),
                    c_load_pf=float(data.get("c_load_pf", 0.25)),
                    alpha_skin_db_per_m_sqrt_ghz=float(
                        data.get("alpha_skin_db_per_m_sqrt_ghz", 8.0)
                    ),
                    alpha_diel_db_per_m_ghz=float(data.get("alpha_diel_db_per_m_ghz", 14.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_adaptive_gci_2d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_adaptive_gci_2d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_adaptive_gci_2d(
                    length_mm=float(data.get("length_mm", 4.0)),
                    width_mm=float(data.get("width_mm", 2.0)),
                    neck_length_mm=float(data.get("neck_length_mm", 1.0)),
                    neck_width_mm=float(data.get("neck_width_mm", 0.6)),
                    copper_thickness_um=float(data.get("copper_thickness_um", 35.0)),
                    nx_coarse=int(data.get("nx_coarse", 12)),
                    ny_coarse=int(data.get("ny_coarse", 6)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pulsed_copper_fvm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pulsed_copper_fvm

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_pulsed_copper_fvm(
                    length_mm=float(data.get("length_mm", 20.0)),
                    width_mm=float(data.get("width_mm", 0.50)),
                    thickness_um=float(data.get("thickness_um", 35.0)),
                    pulse_current_a=float(data.get("pulse_current_a", 18.0)),
                    pulse_ms=float(data.get("pulse_ms", 10.0)),
                    h_sub_w_m2k=float(data.get("h_sub_w_m2k", 250.0)),
                    adiabatic_ends=bool(data.get("adiabatic_ends", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pdn_decap_opt(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pdn_decap_opt

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_pdn_decap_opt(
                    z_target_ohm=float(data.get("z_target_ohm", 0.050)),
                    l_spread_nh=float(data.get("l_spread_nh", 0.35)),
                    max_added=int(data.get("max_added", 10)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_step_tim_void_3d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_step_tim_void_3d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_step_tim_void_3d(
                    power_w=float(data.get("power_w", 12.0)),
                    tim_thickness_mm=float(data.get("tim_thickness_mm", 0.20)),
                    k_tim=float(data.get("k_tim", 3.5)),
                    void_area_fraction=float(data.get("void_area_fraction", 0.15)),
                    pressure_kpa=float(data.get("pressure_kpa", 100.0)),
                    uniform_1d_check=bool(data.get("uniform_1d_check", False)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_via_3d_gci(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_via_3d_gci

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_via_3d_gci(
                    pitch_mm=float(data.get("pitch_mm", 1.2)),
                    board_thickness_mm=float(data.get("board_thickness_mm", 1.6)),
                    drill_radius_mm=float(data.get("drill_radius_mm", 0.15)),
                    plating_um=float(data.get("plating_um", 25.0)),
                    n_base=int(data.get("n_base", 6)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_foster_cauer_rc(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_foster_cauer_rc

        data = self._decode_json_object(body)
        rp = data.get("r_poles_k_w", [0.45, 1.20, 2.80, 4.50])
        tp = data.get("tau_poles_s", [0.002, 0.035, 0.40, 5.0])
        with self.server.solve_semaphore:
            try:
                resp = run_power_foster_cauer_rc(
                    r_poles_k_w=tuple(float(x) for x in rp),
                    tau_poles_s=tuple(float(x) for x in tp),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_electrothermal_3d(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_electrothermal_3d

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_electrothermal_3d(
                    v_drop_v=float(data.get("v_drop_v", 0.025)),
                    cu_thickness_um=float(data.get("cu_thickness_um", 70.0)),
                    h_bot_w_m2k=float(data.get("h_bot_w_m2k", 120.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_board_signoff_bundle(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_signoff_bundle

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_signoff_bundle(
                    trace_width_mm=float(data.get("trace_width_mm", 0.35)),
                    dielectric_h_mm=float(data.get("dielectric_h_mm", 0.20)),
                    er=float(data.get("er", 4.2)),
                    via_current_a=float(data.get("via_current_a", 4.0)),
                    pkg_power_w=float(data.get("pkg_power_w", 10.0)),
                    tim_void_fraction=float(data.get("tim_void_fraction", 0.10)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_impedance_tune_fvm(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_impedance_tune_fvm

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_impedance_tune_fvm(
                    topology=str(data.get("topology", "microstrip")),
                    target_z0_ohm=float(data.get("target_z0_ohm", 50.0)),
                    initial_width_mm=float(data.get("initial_width_mm", 0.25)),
                    height_mm=float(data.get("height_mm", 0.20)),
                    er=float(data.get("er", 4.2)),
                    soldermask_thickness_mm=float(data.get("soldermask_thickness_mm", 0.020)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_mixed_mode_4p(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_mixed_mode_4p

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_mixed_mode_4p(
                    length_mm=float(data.get("length_mm", 50.0)),
                    z_even_ohm=float(data.get("z_even_ohm", 62.0)),
                    z_odd_ohm=float(data.get("z_odd_ohm", 42.0)),
                    freq_ghz=float(data.get("freq_ghz", 5.0)),
                    skew_ps=float(data.get("skew_ps", 0.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_thermal_place_opt(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_thermal_place_opt

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_thermal_place_opt(
                    board_x_mm=float(data.get("board_x_mm", 80.0)),
                    board_y_mm=float(data.get("board_y_mm", 60.0)),
                    h_conv_w_m2k=float(data.get("h_conv_w_m2k", 25.0)),
                    k_xy_w_mk=float(data.get("k_xy_w_mk", 22.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_buck_switch_ode(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_buck_switch_ode

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_buck_switch_ode(
                    v_in_v=float(data.get("v_in_v", 12.0)),
                    duty=float(data.get("duty", 0.275)),
                    f_sw_khz=float(data.get("f_sw_khz", 500.0)),
                    r_load_ohm=float(data.get("r_load_ohm", 1.65)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    @staticmethod
    def _resolve_entry_board_sha256(entry: CachedBoardEntry, board: BoardGeometry) -> str:
        from eprjphys.services.board_voxel_3d_case import _compute_board_geometry_sha256

        raw = entry.raw_bytes
        if raw is not None:
            return hashlib.sha256(raw).hexdigest()
        if entry.source_sha256:
            return str(entry.source_sha256)
        if entry.managed_source_sha256:
            return str(entry.managed_source_sha256)
        if entry.geometry_hash:
            return str(entry.geometry_hash)
        return _compute_board_geometry_sha256(board)

    def _send_multiphysics_validation_error(
        self,
        exc: Exception,
        *,
        error_code: str,
        req_id: str,
        board_token: str | None = None,
    ) -> dict[str, Any]:
        env = translate_bridge_error(
            exc,
            status=int(HTTPStatus.BAD_REQUEST),
            error_code=error_code,
            user_message=getattr(exc, "user_message", None) or str(exc),
            recoverable=True,
        )
        env["run_state"] = "failed"
        env["request_id"] = req_id
        if board_token:
            env["board_token"] = board_token
        self._send_json(HTTPStatus.BAD_REQUEST, env)
        return env

    def _handle_study_multiphysics_voxel(self, body: bytes) -> dict[str, Any]:
        from eprjphys.server.jobs import current_request_id
        from eprjphys.services.board_voxel_3d_case import (
            InputValidationError,
            MemoryBudgetExceededError,
        )
        from eprjphys.services.power_service import run_power_multiphysics

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        board_sha256 = self._resolve_entry_board_sha256(entry, board)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        req_id = current_request_id.get() or self._request_id()

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_multiphysics(
                    board,
                    workflow=data.get("workflow"),
                    component_powers_w=data.get("component_powers_w"),
                    heat_sources=data.get("heat_sources"),
                    power_w=data.get("power_w"),
                    demo_synthetic=data.get("demo_synthetic"),
                    current_a=data.get("current_a"),
                    ports=data.get("ports"),
                    port_mode=data.get("port_mode"),
                    allow_auto_ports=data.get("allow_auto_ports"),
                    t_amb_c=data.get("t_amb_c"),
                    t_init_c=data.get("t_init_c"),
                    h_top_w_m2k=data.get("h_top_w_m2k"),
                    h_bot_w_m2k=data.get("h_bot_w_m2k"),
                    waveform=data.get("waveform"),
                    t_end_s=data.get("t_end_s"),
                    n_steps=data.get("n_steps"),
                    t_on_s=data.get("t_on_s"),
                    duty_cycle=data.get("duty_cycle"),
                    segments=data.get("segments"),
                    time_scheme=data.get("time_scheme"),
                    nx=data.get("nx"),
                    ny=data.get("ny"),
                    memory_budget_mb=data.get("memory_budget_mb"),
                    low_precision_opt_in=data.get("low_precision_opt_in"),
                    materials=data.get("materials"),
                    tolerances=data.get("tolerances"),
                    case_spec=data.get("case_spec"),
                    board_sha256=board_sha256,
                    board_filename=entry.filename,
                    board_index=0,
                    surface="ext_ui",
                )
            except InputValidationError as exc:
                return self._send_multiphysics_validation_error(
                    exc,
                    error_code=exc.error_code,
                    req_id=req_id,
                    board_token=entry.board_token,
                )
            except MemoryBudgetExceededError as exc:
                return self._send_multiphysics_validation_error(
                    exc,
                    error_code="MEMORY_BUDGET_EXCEEDED",
                    req_id=req_id,
                    board_token=entry.board_token,
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc

        resp["request_id"] = req_id
        resp["board_token"] = entry.board_token
        resp["board_geometry_hash"] = str(getattr(entry, "geometry_hash", "") or "")
        if resp.get("run_state") == "cancelled":
            self._send_json(HTTPStatus.CONFLICT, resp)
            return resp
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_multiphysics_voxel_recompute(self, body: bytes) -> dict[str, Any]:
        from eprjphys.server.jobs import current_request_id
        from eprjphys.services.board_voxel_3d_case import (
            InputValidationError,
            MemoryBudgetExceededError,
        )
        from eprjphys.services.power_service import recompute_power_multiphysics_case

        data = self._decode_json_object(body)
        raw_token = str(data.get("board_token") or "").strip()
        raw_path = str(data.get("board_path") or "").strip()
        entry: CachedBoardEntry | None = None
        if raw_token:
            entry = self._require_cached_entry(raw_token)
            board_target: Any = _study_board(entry)
            board_sha256: str | None = self._resolve_entry_board_sha256(entry, board_target)
            board_filename: str | None = entry.filename
            perf_enabled, perf_ratio = self._resolve_performance_mode(data, board_target)
        elif raw_path:
            board_target = Path(raw_path)
            board_sha256 = None
            board_filename = None
            perf_enabled, perf_ratio = False, PERFORMANCE_MODE_RATIO
        else:
            raise BridgeValidationError(
                "Missing required field 'board_token' or 'board_path'."
            )

        case_payload = (
            data.get("case_spec")
            or data.get("case")
            or data.get("case_bundle")
            or data.get("case_json")
        )
        if case_payload is None:
            raise BridgeValidationError(
                "Missing required field 'case_spec'.",
                error_code="INVALID_CASE_SPEC",
            )

        req_id = current_request_id.get() or self._request_id()
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = recompute_power_multiphysics_case(
                    board_target,
                    case_payload,
                    original_result=data.get("original_result"),
                    case_digest=data.get("case_digest"),
                    board_sha256=board_sha256,
                    board_filename=board_filename,
                    board_index=0,
                    surface="ext_ui",
                )
            except InputValidationError as exc:
                return self._send_multiphysics_validation_error(
                    exc,
                    error_code=exc.error_code,
                    req_id=req_id,
                    board_token=entry.board_token if entry is not None else None,
                )
            except MemoryBudgetExceededError as exc:
                return self._send_multiphysics_validation_error(
                    exc,
                    error_code="MEMORY_BUDGET_EXCEEDED",
                    req_id=req_id,
                    board_token=entry.board_token if entry is not None else None,
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc

        resp["request_id"] = req_id
        if entry is not None:
            resp["board_token"] = entry.board_token
            resp["board_geometry_hash"] = str(getattr(entry, "geometry_hash", "") or "")
        if resp.get("run_state") == "cancelled":
            self._send_json(HTTPStatus.CONFLICT, resp)
            return resp
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_switching_loss(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_switching_loss

        data = self._decode_json_object(body)
        for req in ("v_in_v", "v_out_v", "i_out_a", "f_sw_hz", "inductance_h"):
            if data.get(req) is None:
                raise BridgeValidationError(f"Missing required field {req!r}.")
        with self.server.solve_semaphore:
            try:
                resp = run_power_switching_loss(
                    v_in_v=float(data["v_in_v"]),
                    v_out_v=float(data["v_out_v"]),
                    i_out_a=float(data["i_out_a"]),
                    f_sw_hz=float(data["f_sw_hz"]),
                    inductance_h=float(data["inductance_h"]),
                    rds_on_25c_ohm=float(data.get("rds_on_25c_ohm", 0.015)),
                    qg_c=float(data.get("qg_c", 15.0e-9)),
                    c_oss_f=float(data.get("c_oss_f", 200.0e-12)),
                    t_rise_s=float(data.get("t_rise_s", 10.0e-9)),
                    t_fall_s=float(data.get("t_fall_s", 10.0e-9)),
                    r_th_ja_k_w=float(data.get("r_th_ja_k_w", 40.0)),
                    dcr_25c_ohm=float(data.get("dcr_25c_ohm", 0.015)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    sweep_f_sw=bool(data.get("sweep_f_sw", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_diff_via_pair(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_diff_via_pair

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_diff_via_pair(
                    pitch_mm=float(data.get("pitch_mm", 0.80)),
                    drill_mm=float(data.get("drill_mm", 0.25)),
                    pad_mm=float(data.get("pad_mm", 0.45)),
                    antipad_mm=float(data.get("antipad_mm", 0.90)),
                    active_length_mm=float(data.get("active_length_mm", 0.80)),
                    stub_length_mm=float(data.get("stub_length_mm", 0.60)),
                    er=float(data.get("er", 4.0)),
                    tan_delta=float(data.get("tan_delta", 0.015)),
                    n_planes=int(data.get("n_planes", 4)),
                    n_gnd_stitch_vias=int(data.get("n_gnd_stitch_vias", 2)),
                    gnd_stitch_radius_mm=float(data.get("gnd_stitch_radius_mm", 1.0)),
                    z_diff_ref_ohm=float(data.get("z_diff_ref_ohm", 100.0)),
                    f_nyquist_hz=float(data.get("f_nyquist_hz", 14.0e9)),
                    optimize_antipad=bool(data.get("optimize_antipad", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_ac_harmonic_loss(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_ac_harmonic_loss

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_ac_harmonic_loss(
                    waveform=str(data.get("waveform", "triangular")),
                    width_mm=float(data.get("width_mm", 2.0)),
                    thickness_um=float(data.get("thickness_um", 70.0)),
                    gap_um=float(data.get("gap_um", 200.0)),
                    i_dc_a=float(data.get("i_dc_a", 0.0)),
                    i_peak_a=float(data.get("i_peak_a", 1.0)),
                    f_sw_hz=float(data.get("f_sw_hz", 500.0e3)),
                    duty_cycle=float(data.get("duty_cycle", 0.5)),
                    rise_frac=float(data.get("rise_frac", 0.02)),
                    n_harmonics=int(data.get("n_harmonics", 15)),
                    temp_c=float(data.get("temp_c", 25.0)),
                    foil_mode=str(data.get("foil_mode", "analytical_1d")),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_panel_thermal(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_panel_thermal

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_panel_thermal(
                    nx=int(data.get("nx", 3)),
                    ny=int(data.get("ny", 3)),
                    board_width_mm=float(data.get("board_width_mm", 40.0)),
                    board_height_mm=float(data.get("board_height_mm", 40.0)),
                    board_power_w=float(data.get("board_power_w", 2.5)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    h_conv_w_m2k=float(data.get("h_conv_w_m2k", 12.0)),
                    emissivity=float(data.get("emissivity", 0.85)),
                    tab_conductance_w_k=float(data.get("tab_conductance_w_k", 0.08)),
                    edge_cooling_factor=float(data.get("edge_cooling_factor", 1.15)),
                    max_board_temp_c=float(data.get("max_board_temp_c", 85.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_board_thermal_rc(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_board_thermal_rc_on_board

        data = self._decode_json_object(body)
        entry = self._require_cached_entry(data.get("board_token"))
        refdes = str(data.get("refdes") or "").strip()
        if not refdes:
            raise BridgeValidationError("Field 'refdes' is required.")
        board = _study_board(entry)
        perf_enabled, perf_ratio = self._resolve_performance_mode(data, board)
        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            self.server.solve_semaphore,
        ):
            try:
                resp = run_power_board_thermal_rc_on_board(
                    board,
                    refdes=refdes,
                    power_w=float(data.get("power_w", 0.5)),
                    side_mm=float(data.get("side_mm", 6.0)),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    duration_s=float(data.get("duration_s", 5.0)),
                    dt_s=float(data.get("dt_s", 0.25)),
                    n_stages=int(data.get("n_stages", 4)),
                    lateral_bc=str(data.get("lateral_bc", "robin_25d")),
                    assume_nominal_materials=bool(data.get("assume_nominal_materials", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        resp["board_token"] = entry.board_token
        _stamp_performance_metadata(resp, perf_budget)
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_tim_stack(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_tim_stack

        data = self._decode_json_object(body)
        layers = data.get("layers")
        if not isinstance(layers, list) or not layers:
            raise BridgeValidationError("Field 'layers' must be a non-empty array.")
        if data.get("power_w") is None:
            raise BridgeValidationError("Missing required field 'power_w'.")
        with self.server.solve_semaphore:
            try:
                resp = run_power_tim_stack(
                    layers=layers,
                    power_w=float(data["power_w"]),
                    ambient_c=float(data.get("ambient_c", 25.0)),
                    heatsink_area_mm2=float(data.get("heatsink_area_mm2", 2500.0)),
                    heatsink_base_mm=float(data.get("heatsink_base_mm", 3.0)),
                    heatsink_k_w_mk=float(data.get("heatsink_k_w_mk", 200.0)),
                    h_sink_w_m2k=float(data.get("h_sink_w_m2k", 40.0)),
                    tj_max_c=float(data.get("tj_max_c", 125.0)),
                    include_airflow_sweep=bool(data.get("include_airflow_sweep", True)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError, KeyError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_esd_tvs_clamp(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.signal_service import run_signal_esd_tvs_clamp

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_signal_esd_tvs_clamp(
                    v_charge_kv=float(data.get("v_charge_kv", 8.0)),
                    tvs_v_br_v=float(data.get("tvs_v_br_v", 5.5)),
                    tvs_r_dyn_ohm=float(data.get("tvs_r_dyn_ohm", 0.25)),
                    tvs_l_stub_nh=float(data.get("tvs_l_stub_nh", 1.5)),
                    r_series_ohm=float(data.get("r_series_ohm", 10.0)),
                    l_series_nh=float(data.get("l_series_nh", 2.0)),
                    ic_v_clamp_v=float(data.get("ic_v_clamp_v", 7.0)),
                    ic_r_dyn_ohm=float(data.get("ic_r_dyn_ohm", 1.5)),
                    ic_c_pin_pf=float(data.get("ic_c_pin_pf", 5.0)),
                    ic_max_peak_v=float(data.get("ic_max_peak_v", 18.0)),
                    ic_max_peak_a=float(data.get("ic_max_peak_a", 3.5)),
                    duration_ns=float(data.get("duration_ns", 100.0)),
                    dt_ns=float(data.get("dt_ns", 0.1)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_bga_escape(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_bga_escape

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_bga_escape(
                    rows=int(data.get("rows", 16)),
                    cols=int(data.get("cols", 16)),
                    pitch_mm=float(data.get("pitch_mm", 0.80)),
                    pad_mm=float(data.get("pad_mm", 0.40)),
                    trace_width_mm=float(data.get("trace_width_mm", 0.10)),
                    clearance_mm=float(data.get("clearance_mm", 0.10)),
                    dogbone_via_pad_mm=float(data.get("dogbone_via_pad_mm", 0.45)),
                    dogbone_via_drill_mm=float(data.get("dogbone_via_drill_mm", 0.20)),
                    pwr_gnd_ratio=float(data.get("pwr_gnd_ratio", 0.25)),
                    depop_rows=int(data.get("depop_rows", 0)),
                    depop_cols=int(data.get("depop_cols", 0)),
                    hdi_microvia_pad_mm=float(data.get("hdi_microvia_pad_mm", 0.25)),
                    hdi_microvia_drill_mm=float(data.get("hdi_microvia_drill_mm", 0.10)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_pdn_droop(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_pdn_droop

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_pdn_droop(
                    v_nom_v=float(data.get("v_nom_v", 1.2)),
                    droop_limit_pct=float(data.get("droop_limit_pct", 5.0)),
                    c_bulk_f=float(data.get("c_bulk_f", 220.0e-6)),
                    c_cer_f=float(data.get("c_cer_f", 47.0e-6)),
                    esl_cer_h=float(data.get("esl_cer_h", 0.15e-9)),
                    i_base_a=float(data.get("i_base_a", 0.5)),
                    i_step_a=float(data.get("i_step_a", 6.0)),
                    t_rise_s=float(data.get("t_rise_s", 10.0e-9)),
                    duration_s=float(data.get("duration_s", 12.0e-6)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp

    def _handle_study_reliability(self, body: bytes) -> dict[str, Any]:
        from eprjphys.services.power_service import run_power_reliability

        data = self._decode_json_object(body)
        with self.server.solve_semaphore:
            try:
                resp = run_power_reliability(
                    tj_use_c=float(data.get("tj_use_c", 85.0)),
                    tj_rated_c=float(data.get("tj_rated_c", 125.0)),
                    ic_base_life_hours=float(data.get("ic_base_life_hours", 50_000.0)),
                    cap_temp_c=float(data.get("cap_temp_c", 65.0)),
                    cap_rated_c=float(data.get("cap_rated_c", 105.0)),
                    cap_base_hours=float(data.get("cap_base_hours", 5_000.0)),
                    trace_j_use_a_mm2=float(data.get("trace_j_use_a_mm2", 150.0)),
                    trace_j_ref_a_mm2=float(data.get("trace_j_ref_a_mm2", 300.0)),
                    trace_temp_c=float(data.get("trace_temp_c", 75.0)),
                    target_life_hours=float(data.get("target_life_hours", 40_000.0)),
                    surface="ext_ui",
                )
            except (ValueError, TypeError) as exc:
                raise BridgeValidationError(str(exc)) from exc
        self._send_json(HTTPStatus.OK, resp)
        return resp


_BoardHandlersMixin = BoardController
