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
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.demo import (
    DEMO_BOARD_FILENAME,
    DEMO_PROJECT_KEY_SEED,
    DEMO_PROJECT_NAME,
    demo_board_bytes,
    demo_intent_text,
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
        with entry._grid_lock:
            if (dx_mm, cap) in entry.discretizations:
                hits.add("grid_roles")
        if data.get("force_refresh") or data.get("skip_board_audits"):
            return hits
        geometry = entry.geometry_hash
        audit_key = _audit_geometry_key(geometry, entry.intent)
        rp_key = f"{audit_key}:perf" if budget else audit_key
        if self.server.return_path_cache.get(rp_key) is not None:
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
            if self.server.impedance_cache.get(_impedance_cache_key(audit_key, **imp_options)):
                hits.add("impedance")
        board = entry.board
        if entry.intent.stackup_preset:
            board = apply_stackup_preset(board, entry.intent.stackup_preset)
        limits = _extract_layout_limit_overrides(data) or {}
        if (
            self.server.layout_audit_cache.get(
                geometry,
                _layout_input_hash(board, entry.intent),
                canonical_json_fingerprint(limits),
            )
            is not None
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
        return seal_structured_dict(
            payload,
            build_watermark_payload(
                surface="ext_ui",
                install_fp=self.server.telemetry_tracker.config.install_fp,
                build_stamp=self.server.build_info.get("build_stamp", ""),
            ),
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
        from eprjphys.server.thermal_inputs import joule_inputs, thermal_options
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
                dc = None
                if eff_data.get("joule"):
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
            return dict(ok=True, board_token=entry.board_token, **result)

    def _require_thermal_volume(self, data):
        from eprjphys.pipeline import compute_geometry_hash
        from eprjphys.server.thermal_study import resolve_cached_thermal_volume

        entry = self._require_cached_entry(data.get("board_token"))
        board = _study_board(entry)
        geom_hash = entry.geometry_hash if board is entry.board else ""
        if not geom_hash:
            geom_hash = compute_geometry_hash(board)
        vol = resolve_cached_thermal_volume(geom_hash)
        if vol is None:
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

    def _handle_thermal_probe_point(self, body):
        from eprjphys.server.thermal_study import thermal_probe_point

        data = self._decode_json_object(body)
        entry, vol = self._require_thermal_volume(data)
        x_mm = self._parse_spatial_float(data, "x_mm")
        y_mm = self._parse_spatial_float(data, "y_mm")
        with self._maybe_enforce_session_routing(data):
            payload = thermal_probe_point(vol, x_mm, y_mm)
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
        with self._maybe_enforce_session_routing(data):
            try:
                payload = thermal_cross_section(
                    vol,
                    x0_mm,
                    y0_mm,
                    x1_mm,
                    y1_mm,
                    n_samples=n_samples,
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
                with entry._grid_lock:
                    warm = (cfg.dx_mm, cfg.max_ac_cells) in entry.discretizations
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


_BoardHandlersMixin = BoardController
