"""Unified orchestration and service layer for EprjPhys (CLI, HTTP Bridge, and MCP).

Clean-architecture dependency rule:
- Imports ONLY lower domain layers: `core`, `adapters`, `solvers`, `patching`, `report`.
- NEVER imports `eprjphys.server`, `eprjphys.mcp`, or `eprjphys.cli`.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import hashlib
import importlib
import importlib.util
import inspect
import json
import math
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from eprjphys import __version__
from eprjphys.adapters import load_board
from eprjphys.adapters.base import BoardAdapter
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter,
    LcedaCliClient,
    LcedaCliError,
    TransactionalPatchResult,
)
from eprjphys.adapters.topology import complete_rail_roles, draft_project_intent
from eprjphys.core.dc_precheck import (
    DCPrecheck,
    EnvelopePolicy,
    EnvelopeSpec,
    dc_grid,
    dc_reference,
    envelope_spec,
    most_valuable_question,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.evidence import (
    compare_metrics,
    evidence_summary,
    parameter_sources,
    prediction_vs_actual,
    rail_origins,
)
from eprjphys.core.intent import (
    DEFAULT_MAX_IR_DROP_MV,
    UNIT_CURRENT_A,
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    is_ground_net_name,
    load_power_intent,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry, CopperPolygon, Via
from eprjphys.core.net_classification import (
    require_assigned_net,
    signal_pin_roles,
    summarize_unassigned_copper,
)
from eprjphys.core.payload import (
    PREC_A,
    PREC_DRC_MM,
    PREC_J,
    PREC_MM,
    PREC_MOHM,
    PREC_MV,
    PREC_PCT,
    PREC_RATIO,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    canonical_digest,
    compact_value,
    crossing_sort_key,
    dumps_canonical,
    dumps_canonical_yaml,
    hotspot_sort_key,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.stackup_presets import (
    apply_stackup_preset,
    detect_stackup_preset,
    list_stackup_presets,
)
from eprjphys.core.units import MIL_TO_MM, mm_to_m, oz_to_m
from eprjphys.patching.gate import GateOutcome, PatchGate
from eprjphys.patching.generator import (
    DowngradedRecommendation,
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.line_edits import LINE_KINDS, is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.patching.virtual_apply import VirtualPatchSummary, apply_patches_to_geometry
from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    DeviceJunctionTableRow,
    DiffPairTableRow,
    HotspotEntry,
    HtmlReportData,
    ImpedanceTableRow,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    render_interactive_html_report,
    write_interactive_html_report,
)
from eprjphys.result_cache import DEFAULT_CACHE_DIR, ResultCachePool
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.benchmark_reference import (
    evaluate_calibration_suite,
    load_reference_bundle_json,
    run_2r_junction_calibration,
    run_jlc_impedance_calibration,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.dc_ir_25d import (
    DcIr25DResult,
    TerminalSpec,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.dc_types import dc_options
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal
from eprjphys.solvers.gnd_return import (
    GndNoiseIdentification,
    GndPortCache,
    GndReturnScanConfig,
    GndReturnScanResult,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.impedance import (
    BoardImpedanceReport,
    calculate_jlc_impedance,
    scan_board_impedance,
    solve_jlc_trace_width,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.safe_current_envelope import envelope_health, solve_safe_current_envelope
from eprjphys.solvers.stitch_progress import advance as stitch_advance
from eprjphys.solvers.stitch_progress import complete as stitch_complete
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    HeatSourceSpec,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents
from eprjphys.solvers.worker_runner import SolverWorkerError


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _round_pt(pt: tuple[float, float]) -> list[float]:
    return [_q0(pt[0], 5), _q0(pt[1], 5)]


# ---------------------------------------------------------------------------
# 1. Geometry hashing & path/mtime-keyed BoardGeometry caching
# ---------------------------------------------------------------------------


_RING_PACKERS: dict[int, Any] = {
    n: struct.Struct(f"<{2 * n}q").pack for n in range(1, 17)
}
_PACK_5Q = struct.Struct("<5q").pack


def _ring_bytes_5(pts: Sequence[tuple[float, float]]) -> bytes:
    n = len(pts)
    if n == 0:
        return b""
    packer = _RING_PACKERS.get(n)
    if packer is not None:
        _r = round
        try:
            flat: list[int] = []
            for x, y in pts:
                flat.append(int(_r(x * 100_000.0)))
                flat.append(int(_r(y * 100_000.0)))
            return packer(*flat)
        except (TypeError, ValueError, OverflowError):
            _fin = math.isfinite
            safe_flat: list[int] = []
            for x, y in pts:
                fx, fy = float(x), float(y)
                safe_flat.append(int(_r(fx * 100_000.0)) if _fin(fx) else 0)
                safe_flat.append(int(_r(fy * 100_000.0)) if _fin(fy) else 0)
            return packer(*safe_flat)
    arr = np.asarray(pts, dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        arr = np.where(np.isfinite(arr), arr, 0.0)
    return np.rint(arr * 100_000.0).astype("<i8").tobytes()


def _iq_scaled(val: float, scale: float) -> int:
    try:
        return int(round(val * scale))
    except (TypeError, ValueError, OverflowError):
        fval = float(val)
        return int(round(fval * scale)) if math.isfinite(fval) else 0


def _feed_canonical_hash(update: Any, obj: Any) -> None:
    if obj is None:
        update(b"N")
    elif isinstance(obj, bool):
        update(b"T" if obj else b"F")
    elif isinstance(obj, bytes):
        update(b"B" + len(obj).to_bytes(4, "little") + obj)
    elif isinstance(obj, str):
        raw = obj.encode("utf-8")
        update(b"S" + len(raw).to_bytes(4, "little") + raw)
    elif isinstance(obj, int):
        update(b"I" + str(obj).encode("ascii") + b";")
    elif isinstance(obj, float):
        qf = _q0(obj, 9)
        update(b"D" + repr(qf).encode("ascii") + b";")
    elif isinstance(obj, (list, tuple)):
        update(b"L" + len(obj).to_bytes(4, "little"))
        for item in obj:
            _feed_canonical_hash(update, item)
    else:
        raw = str(obj).encode("utf-8")
        update(b"S" + len(raw).to_bytes(4, "little") + raw)


def compute_geometry_hash(board: BoardGeometry) -> str:
    """Compute a deterministic SHA-256 hash of solver-relevant `BoardGeometry`."""
    _rb = _ring_bytes_5
    _iq = _iq_scaled
    _p5 = _PACK_5Q

    stackup = [
        (
            layer.name,
            int(layer.index),
            layer.kind,
            _iq(layer.thickness_m, 1_000_000_000.0),
            layer.material,
            _iq(layer.permittivity, 1_000_000.0) if layer.permittivity is not None else None,
            _iq(layer.loss_tangent, 1_000_000.0) if layer.loss_tangent is not None else None,
            (
                _iq(layer.thermal_k_xy_w_per_mk, 1_000_000.0)
                if layer.thermal_k_xy_w_per_mk is not None
                else None
            ),
            (
                _iq(layer.thermal_k_z_w_per_mk, 1_000_000.0)
                if layer.thermal_k_z_w_per_mk is not None
                else None
            ),
        )
        for layer in sorted(board.stackup, key=lambda item: (item.index, item.name))
    ]
    nets = [
        (name, bool(info.is_power), bool(info.is_ground), bool(info.is_high_speed))
        for name, info in sorted(board.nets.items())
    ]
    polygons = sorted(
        (
            p.layer,
            p.net,
            _rb(p.exterior_mm),
            tuple(sorted(_rb(hole) for hole in p.holes_mm)) if p.holes_mm else (),
        )
        for p in board.polygons
    )

    traces_raw: list[tuple[str, str, bytes]] = []
    _r = round
    try:
        for t in board.traces:
            sx = int(_r(t.start_mm[0] * 100_000.0))
            sy = int(_r(t.start_mm[1] * 100_000.0))
            ex = int(_r(t.end_mm[0] * 100_000.0))
            ey = int(_r(t.end_mm[1] * 100_000.0))
            iw = int(_r(t.width_mm * 100_000.0))
            if (sx, sy) <= (ex, ey):
                traces_raw.append((t.layer, t.net, _p5(sx, sy, ex, ey, iw)))
            else:
                traces_raw.append((t.layer, t.net, _p5(ex, ey, sx, sy, iw)))
    except (TypeError, ValueError, OverflowError):
        traces_raw = []
        for t in board.traces:
            p0 = (_iq(t.start_mm[0], 100_000.0), _iq(t.start_mm[1], 100_000.0))
            p1 = (_iq(t.end_mm[0], 100_000.0), _iq(t.end_mm[1], 100_000.0))
            lo, hi = (p0, p1) if p0 <= p1 else (p1, p0)
            traces_raw.append(
                (t.layer, t.net, _p5(lo[0], lo[1], hi[0], hi[1], _iq(t.width_mm, 100_000.0)))
            )
    traces = sorted(traces_raw)

    vias = sorted(
        (
            v.net,
            v.start_layer,
            v.end_layer,
            bool(v.is_tht_pad),
            _p5(
                _iq(v.x_mm, 100_000.0),
                _iq(v.y_mm, 100_000.0),
                _iq(v.drill_mm, 100_000.0),
                _iq(v.pad_mm, 100_000.0),
                _iq(v.plating_m, 1_000_000_000.0),
            ),
        )
        for v in board.vias
    )
    pads = sorted(
        (
            p.refdes,
            p.pin,
            p.net,
            p.layer,
            bool(p.plated),
            _p5(
                _iq(p.x_mm, 100_000.0),
                _iq(p.y_mm, 100_000.0),
                _iq(p.width_mm, 100_000.0),
                _iq(p.height_mm, 100_000.0),
                _iq(p.drill_mm, 100_000.0),
            ),
            tuple(
                sorted(
                    (
                        _rb(poly.exterior_mm),
                        tuple(sorted(_rb(hole) for hole in poly.holes_mm))
                        if poly.holes_mm
                        else (),
                    )
                    for poly in p.copper_polygons
                )
            )
            if p.copper_polygons
            else (),
        )
        for p in board.pads
    )
    keepouts = sorted(
        (
            k.layer,
            k.reason,
            tuple(sorted(k.prohibit_types)),
            _rb(k.exterior_mm),
        )
        for k in board.keepouts
    )
    outline = (
        (
            _rb(board.outline.exterior_mm),
            tuple(sorted(_rb(c) for c in board.outline.cutouts_mm)),
        )
        if board.outline is not None
        else None
    )
    pours = (
        sorted(
            (p.net, p.layer, int(p.order), _rb(p.exterior_mm))
            for p in board.pours
        )
        if board.pours
        else None
    )
    net_classes = (
        [
            (
                spec.name,
                tuple(spec.nets),
                spec.target_z0_ohm,
                spec.target_zdiff_ohm,
                spec.interface_profile,
            )
            for spec in board.net_classes
        ]
        if board.net_classes
        else None
    )

    h = hashlib.sha256(b"eprjphys:geom:v2\0")
    _feed_canonical_hash(
        h.update,
        (
            stackup,
            board.stackup_preset,
            nets,
            polygons,
            traces,
            vias,
            pads,
            keepouts,
            outline,
            pours,
            net_classes,
        ),
    )
    # A missing footprint and a non-plated drill cannot serve as copper. Extend
    # only affected cache entries. A slot can change shape at a fixed diameter.
    special_pads = sorted(
        (p.refdes, p.pin, p.layer, p.net, p.x_mm, p.y_mm, p.is_placeholder,
         p.is_conductive, _rb(p.drill_outline_mm))
        for p in board.pads
        if p.drill_outline_mm or not p.is_conductive
    )
    if special_pads:
        _feed_canonical_hash(h.update, ("pad_features", special_pads))
    # Only the normalized signal decisions affect these scans. Keep raw pin
    # labels and unrelated BOM metadata out of the physical cache identity.
    roles = signal_pin_roles(board)
    if roles:
        signals = sorted(
            (net, role, bool(net in board.nets and board.nets[net].high_speed_inferred))
            for net, role in roles.items()
        )
        _feed_canonical_hash(h.update, ("signal_roles", signals))
    if board.vias and board.design_rules:
        rules = board.design_rules
        _feed_canonical_hash(h.update, (
            "via_clearance", rules.min_clearance_mm, rules.hole_clearance_mm
        ))
    arc_traces = sorted(
        (
            t.layer,
            t.net,
            min(
                (_iq(t.start_mm[0], 100_000.0), _iq(t.start_mm[1], 100_000.0)),
                (_iq(t.end_mm[0], 100_000.0), _iq(t.end_mm[1], 100_000.0)),
            ),
            max(
                (_iq(t.start_mm[0], 100_000.0), _iq(t.start_mm[1], 100_000.0)),
                (_iq(t.end_mm[0], 100_000.0), _iq(t.end_mm[1], 100_000.0)),
            ),
            _iq(t.width_mm, 100_000.0),
            _iq(t.arc_length_mm, 100_000.0) if t.arc_length_mm is not None else None,
        )
        for t in board.traces
        if t.is_arc
    )
    if arc_traces:
        _feed_canonical_hash(h.update, ("arc_traces", arc_traces))
    return h.hexdigest()


def _revision_parts(board: BoardGeometry) -> tuple[str, str]:
    """Include exact, ordered LINE anchors because public trace indexes are positional."""
    geometry = hashlib.sha256(compute_geometry_hash(board).encode("ascii"))
    _feed_canonical_hash(geometry.update, [
        (t.net, t.layer, t.start_mm, t.end_mm, t.width_mm, t.editable, t.is_arc)
        for t in board.traces
    ])
    _feed_canonical_hash(geometry.update, sorted(
        (c.refdes, c.component_id, c.layer, c.x_mm, c.y_mm, c.angle_deg) for c in board.components
    ))
    _feed_canonical_hash(geometry.update, board.design_rules)
    # A changed part envelope invalidates neighborhood measurements.
    for c in board.components:
        if c.footprint_graphics:
            _feed_canonical_hash(geometry.update, (c.component_id, c.footprint_graphics))
    bom = hashlib.sha256(b"eprjphys:bom:v1")
    _feed_canonical_hash(bom.update, sorted(
        (c.refdes, c.component_id, c.layer, c.footprint, c.footprint_name, c.value, c.dnp,
         tuple(sorted((str(k).strip().casefold(), str(v).strip())
                      for k, v in c.attributes.items())))
        for c in board.components
    ))
    return geometry.hexdigest(), bom.hexdigest()


def _revision_digest(parts: tuple[str, str]) -> str:
    return hashlib.sha256("".join(parts).encode("ascii")).hexdigest()


def compute_board_revision_fingerprint(board: BoardGeometry) -> str:
    """A source revision is independent of the filename and the caller's simulation settings."""
    return _revision_digest(_revision_parts(board))


def _revision_comparison(before, after):
    a, b = _revision_parts(before), _revision_parts(after)
    data = dict(
        evaluation_kind="actual_board_recheck", board_modified_on_disk=False,
        before_board_fingerprint=_revision_digest(a), after_board_fingerprint=_revision_digest(b),
        board_changed=a != b, geometry_changed=a[0] != b[0], bom_changed=a[1] != b[1],
    )
    if a == b:
        data["recheck_notice"] = "unchanged_board_snapshot"
    return data


def _path_signature(board_path: Path) -> tuple[str, int | str, int, int]:
    """Use authenticated content for sealed boards and stat metadata for ordinary files."""
    resolved = board_path.resolve()
    if resolved.is_file():
        from eprjphys.core.vault_crypto import MAGIC_EPV1

        with resolved.open("rb") as stream:
            sealed = stream.read(4) == MAGIC_EPV1
        if sealed:
            from eprjphys.vcs.archive import compute_file_sha256

            parts = [resolved]
            if resolved.suffix.lower() == ".kicad_pcb":
                parts.extend(
                    p for ext in (".kicad_pro", ".kicad_sch")
                    if (p := resolved.with_suffix(ext)).is_file()
                )
            stamp = "|".join(f"{p.suffix}:{compute_file_sha256(p)}" for p in parts)
            return (str(resolved), stamp, resolved.stat().st_size, len(parts))
    if resolved.is_file() and resolved.suffix.lower() == ".eprj3":
        resolved = resolved.parent
    if resolved.is_file():
        st = resolved.stat()
        if resolved.suffix.lower() in {".kicad_pcb", ".kicad_pro"}:
            peers = [
                resolved.with_suffix(ext) for ext in (".kicad_pcb", ".kicad_pro", ".kicad_sch")
            ]
            stats = [peer.stat() for peer in peers if peer.is_file()]
            return (
                str(resolved),
                max(s.st_mtime_ns for s in stats),
                sum(s.st_size for s in stats),
                len(stats),
            )
        return (str(resolved), int(st.st_mtime_ns), int(st.st_size), 1)
    if resolved.is_dir():
        max_mtime = int(resolved.stat().st_mtime_ns)
        total_size = 0
        count = 0
        for fp in sorted(resolved.rglob("*")):
            if fp.is_file():
                try:
                    st = fp.stat()
                except OSError:
                    continue
                count += 1
                total_size += int(st.st_size)
                if int(st.st_mtime_ns) > max_mtime:
                    max_mtime = int(st.st_mtime_ns)
        return (str(resolved), max_mtime, total_size, count)
    raise FileNotFoundError(f"Board path not found: {board_path}")


class BoardGeometryCache:
    """Thread-safe LRU cache of parsed `BoardGeometry` keyed by path + mtime/size signature."""

    def __init__(self, max_entries: int = 16) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[
            tuple[str, int | str, int, int, str], tuple[BoardGeometry, str]
        ] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get_or_load(
        self,
        board_path: Path | str,
        *,
        force_refresh: bool = False,
    ) -> BoardGeometry:
        path = Path(board_path)
        from eprjphys.core.vault_crypto import vault_key_fingerprint

        sig = (*_path_signature(path), vault_key_fingerprint())
        if not force_refresh:
            with self._lock:
                cached = self._entries.get(sig)
                if cached is not None:
                    self._entries.move_to_end(sig)
                    self._hits += 1
                    return cached[0]

        board = load_board(path)
        geom_hash = compute_geometry_hash(board)
        with self._lock:
            self._misses += 1
            # Evict stale signatures for the same resolved path.
            resolved_str = sig[0]
            for old_key in [k for k in self._entries if k[0] == resolved_str and k != sig]:
                del self._entries[old_key]
            self._entries[sig] = (board, geom_hash)
            self._entries.move_to_end(sig)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return board

    def invalidate(self, board_path: Path | str | None = None) -> int:
        with self._lock:
            if board_path is None:
                n = len(self._entries)
                self._entries.clear()
                return n
            target = str(Path(board_path).resolve())
            removed = 0
            for key in [k for k in self._entries if k[0] == target]:
                del self._entries[key]
                removed += 1
            return removed

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


_BOARD_GEOMETRY_CACHE = BoardGeometryCache(max_entries=16)


def get_board_cache() -> BoardGeometryCache:
    return _BOARD_GEOMETRY_CACHE


def load_board_cached(
    board_path: Path | str,
    *,
    force_refresh: bool = False,
) -> BoardGeometry:
    """Load `BoardGeometry` using the process-wide path/mtime-keyed cache."""
    t0_ns = time.perf_counter_ns()
    p = Path(board_path)
    raw_ext = p.suffix.lower().lstrip(".") if p.suffix else ("dir" if p.is_dir() else "unknown")
    safe_fmt = raw_ext if raw_ext in {
        "epro2", "eprj3", "eprj", "epcb2", "epcb", "kicad_pcb", "json", "dir"
    } else "other"
    try:
        board = _BOARD_GEOMETRY_CACHE.get_or_load(board_path, force_refresh=force_refresh)
    except Exception as exc:
        with contextlib.suppress(Exception):
            from eprjphys.core.telemetry import get_telemetry_tracker

            dur_ms = max(0.0, (time.perf_counter_ns() - t0_ns) / 1_000_000.0)
            get_telemetry_tracker().track(
                "board.import",
                surface="solver",
                properties={"format": safe_fmt, "force_refresh": bool(force_refresh)},
                duration_ms=dur_ms,
                status="error",
                error_code=type(exc).__name__,
            )
        raise
    with contextlib.suppress(Exception):
        from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker

        dur_ms = max(0.0, (time.perf_counter_ns() - t0_ns) / 1_000_000.0)
        get_telemetry_tracker().track(
            "board.import",
            surface="solver",
            properties={
                "format": safe_fmt,
                "force_refresh": bool(force_refresh),
                "layers_bucket": bucket_count(len(board.layers)),
                "nets_bucket": bucket_count(len(board.nets)),
            },
            duration_ms=dur_ms,
            status="ok",
        )
    return board


def invalidate_board_cache(board_path: Path | str | None = None) -> int:
    """Invalidate one path or all entries in the process-wide `BoardGeometry` cache."""
    return _BOARD_GEOMETRY_CACHE.invalidate(board_path)


def _ensure_board(
    board_or_path: BoardGeometry | Path | str,
    *,
    force_refresh: bool = False,
) -> BoardGeometry:
    if isinstance(board_or_path, BoardGeometry):
        return board_or_path
    return load_board_cached(board_or_path, force_refresh=force_refresh)


def resolve_epcb2_file(board_path: Path) -> Path | None:
    if board_path.is_file() and board_path.suffix.lower() == ".epcb2":
        return board_path
    if board_path.is_dir():
        matches = sorted(board_path.rglob("*.epcb2"))
        if matches:
            return matches[0]
    return None


# ---------------------------------------------------------------------------
# 2. Power-intent load/save, rail resolution, and role inspection
# ---------------------------------------------------------------------------


def _rail_field_names() -> set[str]:
    return {f.name for f in dataclasses.fields(PowerRailIntent)}


def _device_field_names() -> set[str]:
    return {f.name for f in dataclasses.fields(DevicePowerIntent)}


def _clean_float_map(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or v is None or isinstance(v, bool):
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv) and fv >= 0.0:
            out[key] = fv
    return out


def _safe_load_power_intent(path: Path) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    """Load `power-intent.yaml`, preserving Phase 3 per-load fields even pre-merge."""
    from eprjphys.vcs.archive import materialized_board_path

    with materialized_board_path(path) as source:
        return _load_intent_source(source)


def _load_intent_source(path: Path) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    try:
        loaded = load_power_intent(path)
        return loaded, _read_yaml_extra_rail_fields(path)
    except TypeError as exc:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, Mapping):
            raise ValueError(f"Expected YAML mapping in {path}") from exc
        return intent_from_dict(raw)


def load_or_draft_intent(
    board: BoardGeometry | None = None,
    *,
    board_path: Path | str | None = None,
    intent_path: Path | str | None = None,
) -> tuple[PowerIntent, str]:
    """Load `power-intent.yaml` if present, otherwise draft from board."""
    if board is None and board_path is not None:
        board = load_board_cached(board_path)
    path = Path(board_path) if board_path is not None else None
    if intent_path is not None:
        ip = Path(intent_path)
        if ip.is_file():
            loaded, _ = _safe_load_power_intent(ip)
            if board and any(not r.source_refs or not r.load_refs for r in loaded.rails):
                loaded = complete_rail_roles(loaded, draft_project_intent(board, path))
            return loaded, "file"
    if board is None:
        return PowerIntent(), "empty"
    return draft_project_intent(board, path), "draft"


def intent_to_dict(
    intent: PowerIntent,
    *,
    include_notes: bool = False,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize `PowerIntent` to a rich UI/API dictionary preserving per-load fields."""
    rails_list: list[dict[str, Any]] = []
    for r in sorted(intent.rails, key=lambda item: item.net):
        item: dict[str, Any] = {
            "net": r.net,
            "nominal_voltage_v": (
                quantize_float(r.nominal_voltage_v, PREC_V)
                if r.nominal_voltage_v is not None
                else None
            ),
            "max_current_a": (
                quantize_float(r.max_current_a, PREC_A) if r.max_current_a is not None else None
            ),
            "max_ir_drop_mv": _q0(r.max_ir_drop_mv, PREC_MV),
            "budget_explicit": r.has_drop_budget,
            "role_source": r.role_source,
            "voltage_inferred": r.voltage_inferred,
            "supply_limit_a": r.supply_limit_a,
            "load_limits_a": dict(r.load_limits_a),
            "suggested_current_a": (
                quantize_float(r.suggested_current_a, PREC_A)
                if r.suggested_current_a is not None
                else None
            ),
            "optional_load_refs": list(r.optional_load_refs),
            "source_refs": list(dict.fromkeys(r.source_refs)),
            "load_refs": list(dict.fromkeys(r.load_refs)),
            "sink_refs": list(dict.fromkeys(r.load_refs)),
            "decoupling_cap_refs": list(dict.fromkeys(r.decoupling_cap_refs)),
            "confirmed": bool(r.confirmed),
        }
        if r.field_provenance:
            item["field_provenance"] = dict(r.field_provenance)
        sugg_i = getattr(r, "suggested_current_a", None)
        if sugg_i is not None:
            sugg_q = quantize_float(sugg_i, PREC_A)
            if sugg_q is not None:
                item["suggested_current_a"] = sugg_q
        rail_fp = getattr(r, "field_provenance", None)
        if isinstance(rail_fp, Mapping) and rail_fp:
            item["field_provenance"] = dict(rail_fp)
        if include_notes and r.note:
            item["note"] = r.note

        # Forward per-load currents/weights from PowerRailIntent if @solver added them,
        # or from extra_rail_fields sidecar.
        sc = _clean_float_map(getattr(r, "sink_currents", None))
        sw = _clean_float_map(getattr(r, "sink_weights", None))
        ret_gnd = getattr(r, "return_gnd_net", None)
        if extra_rail_fields and r.net in extra_rail_fields:
            ext = extra_rail_fields[r.net]
            if not sc:
                sc = _clean_float_map(ext.get("sink_currents"))
            if not sw:
                sw = _clean_float_map(ext.get("sink_weights") or ext.get("load_weights"))
            if not ret_gnd and ext.get("return_gnd_net"):
                ret_gnd = str(ext["return_gnd_net"])
        item["sink_currents"] = {k: _q0(v, PREC_A) for k, v in sorted(sc.items())}
        item["sink_weights"] = {k: _q0(v, 4) for k, v in sorted(sw.items())}
        if ret_gnd:
            item["return_gnd_net"] = str(ret_gnd)
        rails_list.append(item)

    devices_list: list[dict[str, Any]] = []
    for d in sorted(intent.devices, key=lambda item: item.refdes):
        d_item: dict[str, Any] = {
            "refdes": d.refdes,
            "dissipation_w": (
                quantize_float(d.dissipation_w, PREC_W) if d.dissipation_w is not None else None
            ),
            "theta_ja_c_per_w": (
                quantize_float(d.theta_ja_c_per_w, PREC_TEMP_C)
                if d.theta_ja_c_per_w is not None
                else None
            ),
            "confirmed": bool(d.confirmed),
            "note": d.note if include_notes else "",
        }
        if d.estimated_dissipation_w is not None:
            d_item["estimated_dissipation_w"] = quantize_float(d.estimated_dissipation_w, PREC_W)
        if d.power_source:
            d_item["power_source"] = d.power_source
        if d.power_confidence:
            d_item["power_confidence"] = d.power_confidence
        if d.power_basis:
            d_item["power_basis"] = d.power_basis
        if d.thermal_source:
            d_item["thermal_source"] = d.thermal_source
        if d.thermal_basis:
            d_item["thermal_basis"] = d.thermal_basis
        if d.field_provenance:
            d_item["field_provenance"] = dict(d.field_provenance)
        if d.package_family and d.package_family.strip():
            d_item["package_family"] = d.package_family.strip()
        if d.theta_jb_c_per_w is not None:
            d_item["theta_jb_c_per_w"] = quantize_float(d.theta_jb_c_per_w, PREC_TEMP_C)
        if d.theta_jc_c_per_w is not None:
            d_item["theta_jc_c_per_w"] = quantize_float(d.theta_jc_c_per_w, PREC_TEMP_C)
        if d.heatsink_rth_c_per_w is not None:
            d_item["heatsink_rth_c_per_w"] = quantize_float(d.heatsink_rth_c_per_w, PREC_TEMP_C)
        if d.tj_max_c is not None:
            d_item["tj_max_c"] = quantize_float(d.tj_max_c, PREC_TEMP_C)
        if d.layer and d.layer.strip():
            d_item["layer"] = d.layer.strip()
        if d.footprint_size_mm is not None and len(d.footprint_size_mm) == 2:
            d_item["footprint_size_mm"] = [
                quantize_float(d.footprint_size_mm[0], PREC_MM),
                quantize_float(d.footprint_size_mm[1], PREC_MM),
            ]
        est_w = getattr(d, "estimated_dissipation_w", None)
        if est_w is not None:
            est_q = quantize_float(est_w, PREC_W)
            if est_q is not None:
                d_item["estimated_dissipation_w"] = est_q
        for skey in (
            "power_source",
            "power_confidence",
            "power_basis",
            "thermal_source",
            "thermal_basis",
        ):
            sval = getattr(d, skey, None)
            if isinstance(sval, str) and sval.strip():
                d_item[skey] = sval.strip()
        dev_fp = getattr(d, "field_provenance", None)
        if isinstance(dev_fp, Mapping) and dev_fp:
            d_item["field_provenance"] = dict(dev_fp)
        devices_list.append(d_item)

    out: dict[str, Any] = {
        "schema_version": intent.schema_version,
        "ambient_temp_c": _q0(intent.ambient_temp_c, PREC_TEMP_C),
        "ground_nets": sorted(dict.fromkeys(intent.ground_nets)),
        "rails": rails_list,
        "devices": devices_list,
    }
    if intent.stackup_preset and intent.stackup_preset.strip():
        out["stackup_preset"] = intent.stackup_preset.strip()
    out.update({k: v for k, v in intent.to_compact_dict().items() if k not in out})
    return out


def intent_from_dict(
    data: Mapping[str, Any],
    *,
    base_intent: PowerIntent | None = None,
) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    """Parse a JSON/YAML mapping into `(PowerIntent, extra_rail_fields)` cleanly."""
    rail_fields = _rail_field_names()
    dev_fields = _device_field_names()
    extra_rail_fields: dict[str, dict[str, Any]] = {}

    schema_version = str(
        data.get("schema_version", base_intent.schema_version if base_intent else "0.1")
    )
    ambient_raw = data.get("ambient_temp_c", base_intent.ambient_temp_c if base_intent else 25.0)
    ambient_temp_c = float(ambient_raw) if ambient_raw is not None else 25.0
    ground_nets = [
        str(g).strip()
        for g in (
            data.get("ground_nets")
            if data.get("ground_nets") is not None
            else (base_intent.ground_nets if base_intent else [])
        )
        if str(g).strip()
    ]

    rails_in = data.get("rails")
    rails_out: list[PowerRailIntent] = []
    if isinstance(rails_in, Sequence) and not isinstance(rails_in, (str, bytes)):
        for raw_r in rails_in:
            if not isinstance(raw_r, Mapping):
                continue
            net_name = str(raw_r.get("net") or "").strip()
            if not net_name:
                continue
            src_refs = [str(x).strip() for x in (raw_r.get("source_refs") or []) if str(x).strip()]
            raw_loads = (
                raw_r.get("load_refs")
                if raw_r.get("load_refs") is not None
                else raw_r.get("sink_refs")
            )
            load_refs = [str(x).strip() for x in (raw_loads or []) if str(x).strip()]
            cap_refs = [
                str(x).strip() for x in (raw_r.get("decoupling_cap_refs") or []) if str(x).strip()
            ]
            v_raw = raw_r.get("nominal_voltage_v")
            if v_raw is None:
                v_raw = raw_r.get("nominal_v")
            i_raw = raw_r.get("max_current_a")
            drop_raw = raw_r.get("max_ir_drop_mv", DEFAULT_MAX_IR_DROP_MV)
            kwargs: dict[str, Any] = {
                "net": net_name,
                "nominal_voltage_v": float(v_raw) if v_raw is not None else None,
                "max_current_a": float(i_raw) if i_raw is not None else None,
                "supply_limit_a": raw_r.get("supply_limit_a"),
                "load_limits_a": raw_r.get("load_limits_a") or {},
                "source_refs": list(dict.fromkeys(src_refs)),
                "load_refs": list(dict.fromkeys(load_refs)),
                "max_ir_drop_mv": (
                    float(drop_raw) if drop_raw is not None else DEFAULT_MAX_IR_DROP_MV
                ),
                "confirmed": raw_r.get("confirmed") is True,
                "role_source": str(raw_r.get("role_source") or "intent"),
                "voltage_inferred": raw_r.get("voltage_inferred") is True,
                "budget_explicit": raw_r.get(
                    "budget_explicit", raw_r.get("max_ir_drop_mv") is not None
                )
                is True,
                "optional_load_refs": [str(r) for r in raw_r.get("optional_load_refs") or []],
                "decoupling_cap_refs": list(dict.fromkeys(cap_refs)),
            }
            sugg_raw = raw_r.get("suggested_current_a")
            if sugg_raw is not None and "suggested_current_a" in rail_fields:
                kwargs["suggested_current_a"] = float(sugg_raw)
            raw_rfp = raw_r.get("field_provenance")
            if isinstance(raw_rfp, Mapping) and raw_rfp and "field_provenance" in rail_fields:
                kwargs["field_provenance"] = dict(raw_rfp)
            if raw_r.get("note"):
                kwargs["note"] = str(raw_r["note"])

            sc = _clean_float_map(raw_r.get("sink_currents"))
            sw = _clean_float_map(raw_r.get("sink_weights") or raw_r.get("load_weights"))
            ret_gnd = raw_r.get("return_gnd_net")
            ret_gnd_clean = (
                str(ret_gnd).strip() if isinstance(ret_gnd, str) and ret_gnd.strip() else None
            )
            if sc or sw or ret_gnd_clean:
                extra_rail_fields[net_name] = {
                    "sink_currents": sc,
                    "sink_weights": sw,
                    **({"return_gnd_net": ret_gnd_clean} if ret_gnd_clean else {}),
                }
            if "sink_currents" in rail_fields:
                kwargs["sink_currents"] = sc
            if "sink_weights" in rail_fields:
                kwargs["sink_weights"] = sw
            if "return_gnd_net" in rail_fields and ret_gnd_clean is not None:
                kwargs["return_gnd_net"] = ret_gnd_clean
            rails_out.append(PowerRailIntent(**kwargs))
    elif base_intent is not None:
        rails_out = list(base_intent.rails)

    devices_in = data.get("devices")
    devices_out: list[DevicePowerIntent] = []
    if isinstance(devices_in, Sequence) and not isinstance(devices_in, (str, bytes)):
        for raw_d in devices_in:
            if not isinstance(raw_d, Mapping):
                continue
            ref = str(raw_d.get("refdes") or "").strip()
            if not ref:
                continue
            p_raw = raw_d.get("dissipation_w")
            if p_raw is None:
                p_raw = raw_d.get("power_w")
            rth_raw = raw_d.get("theta_ja_c_per_w")
            dkw: dict[str, Any] = {
                "refdes": ref,
                "dissipation_w": float(p_raw) if p_raw is not None else None,
                "theta_ja_c_per_w": float(rth_raw) if rth_raw is not None else None,
                "confirmed": raw_d.get("confirmed") is True,
            }
            if raw_d.get("note"):
                dkw["note"] = str(raw_d["note"])
            raw_pkg = raw_d.get("package_family")
            if isinstance(raw_pkg, str) and raw_pkg.strip():
                dkw["package_family"] = raw_pkg.strip()
            for fkey in (
                "estimated_dissipation_w",
                "theta_jb_c_per_w",
                "theta_jc_c_per_w",
                "heatsink_rth_c_per_w",
                "tj_max_c",
            ):
                fval = raw_d.get(fkey)
                if fval is None and fkey == "tj_max_c":
                    fval = raw_d.get("t_j_max_c")
                if fval is not None:
                    dkw[fkey] = float(fval)
            for skey in (
                "power_source",
                "power_confidence",
                "power_basis",
                "thermal_source",
                "thermal_basis",
            ):
                sval = raw_d.get(skey)
                if isinstance(sval, str) and sval.strip():
                    dkw[skey] = sval.strip()
            raw_dfp = raw_d.get("field_provenance")
            if isinstance(raw_dfp, Mapping) and raw_dfp:
                dkw["field_provenance"] = dict(raw_dfp)
            raw_layer = raw_d.get("layer")
            if not (isinstance(raw_layer, str) and raw_layer.strip()):
                raw_layer = raw_d.get("mounting_side")
            if isinstance(raw_layer, str) and raw_layer.strip():
                dkw["layer"] = raw_layer.strip()
            raw_fp = raw_d.get("footprint_size_mm")
            if isinstance(raw_fp, (list, tuple)) and len(raw_fp) == 2:
                dkw["footprint_size_mm"] = (float(raw_fp[0]), float(raw_fp[1]))
            # Filter to accepted fields for forward/backward compatibility.
            dkw = {k: v for k, v in dkw.items() if k in dev_fields}
            devices_out.append(DevicePowerIntent(**dkw))
    elif base_intent is not None:
        devices_out = list(base_intent.devices)

    raw_preset = data.get(
        "stackup_preset",
        base_intent.stackup_preset if base_intent else None,
    )
    stackup_preset = (
        str(raw_preset).strip() if isinstance(raw_preset, str) and raw_preset.strip() else None
    )
    intent = PowerIntent(
        schema_version=schema_version,
        ambient_temp_c=ambient_temp_c,
        ground_nets=list(dict.fromkeys(ground_nets)),
        rails=rails_out,
        devices=devices_out,
        stackup_preset=stackup_preset,
    )
    from eprjphys.core.component_models import LoadGroupIntent
    from eprjphys.core.intent import RegulatorIntent, power_intent_from_dict

    ext_keys = (
        "loads",
        "regulators",
        "series_links",
        "analysis",
        "models",
        "provenance",
        "bucks",
        "boosts",
        "dismissed_items",
        "c_at_bias",
    )
    ext_payload: dict[str, Any] = {k: data[k] for k in ext_keys if k in data}
    if isinstance(ext_payload.get("regulators"), Sequence) and not isinstance(
        ext_payload["regulators"], (str, bytes)
    ):
        reg_fields = {f.name for f in dataclasses.fields(RegulatorIntent)}
        cleaned_regs: list[Any] = []
        for raw_reg in ext_payload["regulators"]:
            if not isinstance(raw_reg, Mapping):
                cleaned_regs.append(raw_reg)
                continue
            rdict = dict(raw_reg)
            if rdict.get("voltage_v") is None and rdict.get("v_out_v") is not None:
                rdict["voltage_v"] = rdict["v_out_v"]
            if rdict.get("efficiency_pct") is None and rdict.get("efficiency") is not None:
                eff = float(rdict["efficiency"])
                rdict["efficiency_pct"] = eff * 100.0 if 0.0 < eff <= 1.0 else eff
            cleaned_regs.append({k: v for k, v in rdict.items() if k in reg_fields})
        ext_payload["regulators"] = cleaned_regs
    load_prov_from_items: dict[str, dict[str, Any]] = {}
    if isinstance(ext_payload.get("loads"), Sequence) and not isinstance(
        ext_payload["loads"], (str, bytes)
    ):
        load_fields = {f.name for f in dataclasses.fields(LoadGroupIntent)}
        cleaned_loads: list[Any] = []
        for raw_load in ext_payload["loads"]:
            if not isinstance(raw_load, Mapping):
                cleaned_loads.append(raw_load)
                continue
            ldict = dict(raw_load)
            if ldict.get("current_a") is None and ldict.get("i_dc_a") is not None:
                ldict["current_a"] = float(ldict["i_dc_a"])
            if (
                ldict.get("dc_tolerance") is None
                and ldict.get("total_tolerance") is None
                and ldict.get("tolerance_pct") is not None
            ):
                ldict["dc_tolerance"] = f"{ldict['tolerance_pct']}%"
            raw_lfp = ldict.get("field_provenance")
            l_ref = str(ldict.get("refdes") or "").strip()
            l_net = str(ldict.get("net") or "").strip()
            if isinstance(raw_lfp, Mapping) and raw_lfp and l_ref and l_net:
                load_prov_from_items[f"{l_ref}.{l_net}"] = dict(raw_lfp)
            cleaned_loads.append({k: v for k, v in ldict.items() if k in load_fields})
        ext_payload["loads"] = cleaned_loads

    extra = power_intent_from_dict(ext_payload)
    for key in ext_keys:
        setattr(
            intent, key, getattr(extra if key in data or base_intent is None else base_intent, key)
        )
    if load_prov_from_items:
        analysis_copy = dict(intent.analysis) if isinstance(intent.analysis, Mapping) else {}
        inf_copy = (
            dict(analysis_copy["inference"])
            if isinstance(analysis_copy.get("inference"), Mapping)
            else {}
        )
        lp_copy = (
            dict(inf_copy["load_provenance"])
            if isinstance(inf_copy.get("load_provenance"), Mapping)
            else {}
        )
        lp_copy.update(load_prov_from_items)
        inf_copy["load_provenance"] = lp_copy
        analysis_copy["inference"] = inf_copy
        intent.analysis = analysis_copy
    return intent, extra_rail_fields


def _read_yaml_extra_rail_fields(
    intent_path: Path | None,
) -> dict[str, dict[str, dict[str, float]]]:
    """Read `sink_currents`/`sink_weights` directly from YAML when not yet on `PowerRailIntent`."""
    if intent_path is None or not intent_path.is_file():
        return {}
    try:
        from eprjphys.vcs.archive import read_board_bytes

        raw = yaml.safe_load(read_board_bytes(intent_path).decode("utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    extras: dict[str, dict[str, dict[str, float]]] = {}
    for item in raw.get("rails", []) or []:
        if not isinstance(item, Mapping):
            continue
        net = str(item.get("net") or "").strip()
        if not net:
            continue
        sc = _clean_float_map(item.get("sink_currents"))
        sw = _clean_float_map(item.get("sink_weights") or item.get("load_weights"))
        if sc or sw:
            extras[net] = {"sink_currents": sc, "sink_weights": sw}
    return extras


def save_intent(
    intent_data: PowerIntent | Mapping[str, Any],
    intent_path: Path | str,
    *,
    board: BoardGeometry | None = None,
    include_notes: bool = False,
) -> PowerIntent:
    """Save `PowerIntent` (or dict payload) cleanly to `power-intent.yaml`."""
    out_path = Path(intent_path)
    if isinstance(intent_data, PowerIntent):
        intent = intent_data
        extra_fields: dict[str, dict[str, Any]] = {}
    else:
        base_intent = draft_power_intent_from_board(board) if board is not None else None
        intent, extra_fields = intent_from_dict(intent_data, base_intent=base_intent)

    payload = intent.to_compact_dict(include_notes=include_notes)
    # Preserve per-load sink_currents / sink_weights / return_gnd_net in YAML even if
    # PowerRailIntent does not yet serialize them natively.
    if extra_fields and isinstance(payload.get("rails"), list):
        for r_dict in payload["rails"]:
            net = r_dict.get("net")
            if net in extra_fields:
                sc = extra_fields[net].get("sink_currents") or {}
                sw = extra_fields[net].get("sink_weights") or {}
                ret_gnd = extra_fields[net].get("return_gnd_net")
                if sc and "sink_currents" not in r_dict:
                    r_dict["sink_currents"] = {k: _q0(v, PREC_A) for k, v in sorted(sc.items())}
                if sw and "sink_weights" not in r_dict:
                    r_dict["sink_weights"] = {k: _q0(v, 4) for k, v in sorted(sw.items())}
                if ret_gnd and "return_gnd_net" not in r_dict:
                    r_dict["return_gnd_net"] = str(ret_gnd)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(dumps_canonical_yaml(payload), encoding="utf-8", newline="\n")
    return intent


def resolve_rail_inputs_with_provenance(board, **kwargs):
    """Return the original five rail inputs and a separate source map for the same solve."""
    path = kwargs.get("intent_path")
    intent = kwargs.get("intent")
    if intent is None:
        intent = _safe_load_power_intent(path)[0] if path else draft_project_intent(board)
    args = {k: kwargs[k] for k in ("net", "source_refs", "sink_refs", "voltage_v", "current_a")
            if k in kwargs}
    values = resolve_rail_inputs(board, intent=intent, **args)
    origins = rail_origins(intent, *values[:3], kwargs, from_file=path is not None)
    return values, parameter_sources(origins)


def resolve_rail_inputs(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
) -> tuple[str, list[str], list[str], float, float]:
    """Resolve `(target_net, source_refs, sink_refs, voltage_v, current_a)` deterministically."""
    if voltage_v is not None:
        if isinstance(voltage_v, bool):
            raise ValueError(
                "Parameter 'voltage_v' must be a finite positive number (> 0 V), "
                f"got {voltage_v!r}."
            )
        parsed_v = float(voltage_v)
        if not math.isfinite(parsed_v) or parsed_v <= 0.0:
            raise ValueError(
                "Parameter 'voltage_v' must be a finite positive number (> 0 V), "
                f"got {voltage_v!r}."
            )
    if net is not None:
        require_assigned_net(net)
    if intent is None:
        if intent_path is not None:
            intent, _ = _safe_load_power_intent(intent_path)
        else:
            intent = draft_project_intent(board)

    if net is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = pick_default_rail(board, intent)
        require_assigned_net(target_net)
    else:
        target_net = net
        matching = next((r for r in intent.rails if r.net == net), None)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs] if matching is not None else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        if not auto_snk and len(auto_src) >= 2:
            primary_src = auto_src[:1]
            auto_snk = list(
                dict.fromkeys([*auto_src[1:], *(r for r in pad_refs if r not in primary_src)])
            )
            auto_src = primary_src
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else UNIT_CURRENT_A
        )

    final_src = source_refs if source_refs else auto_src
    final_snk = sink_refs if sink_refs else auto_snk
    if not final_src or not final_snk:
        raise ValueError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk})."
        )
    resolved_v = float(voltage_v if voltage_v is not None else auto_v)
    if not math.isfinite(resolved_v) or resolved_v <= 0.0:
        raise ValueError(
            f"Resolved rail voltage must be a finite positive number (> 0 V), got {resolved_v!r}."
        )
    return (
        target_net,
        list(final_src),
        list(final_snk),
        resolved_v,
        float(current_a if current_a is not None else auto_i),
    )


def _extract_intent_extras(
    intent: PowerIntent | None,
    target_net: str,
    *,
    intent_path: Path | None = None,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], float]:
    """Extract `(sink_currents, sink_weights, device_powers_w, max_ir_drop_mv)` from intent."""
    sink_currents: dict[str, float] = {}
    sink_weights: dict[str, float] = {}
    device_powers_w: dict[str, float] = {}
    max_ir_drop_mv: float = DEFAULT_MAX_IR_DROP_MV

    if intent is not None:
        matching = next((r for r in intent.rails if r.net == target_net), None)
        if matching is not None:
            max_ir_drop_mv = float(matching.max_ir_drop_mv or DEFAULT_MAX_IR_DROP_MV)
            sink_currents.update(_clean_float_map(getattr(matching, "sink_currents", None)))
            sink_weights.update(_clean_float_map(getattr(matching, "sink_weights", None)))
        for dev in intent.devices:
            if dev.refdes and dev.dissipation_w is not None and dev.dissipation_w > 0.0:
                device_powers_w[dev.refdes] = float(dev.dissipation_w)

    if intent_path is not None:
        file_extras = _read_yaml_extra_rail_fields(intent_path)
        if target_net in file_extras:
            if not sink_currents:
                sink_currents.update(file_extras[target_net].get("sink_currents") or {})
            if not sink_weights:
                sink_weights.update(file_extras[target_net].get("sink_weights") or {})

    if extra_rail_fields and target_net in extra_rail_fields:
        ext = extra_rail_fields[target_net]
        if not sink_currents:
            sink_currents.update(_clean_float_map(ext.get("sink_currents")))
        if not sink_weights:
            sink_weights.update(
                _clean_float_map(ext.get("sink_weights") or ext.get("load_weights"))
            )

    return sink_currents, sink_weights, device_powers_w, max_ir_drop_mv


def inspect_rail_roles(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return auto-detected or intent-configured component roles for a rail."""
    if intent is None:
        intent, _ = load_or_draft_intent(board, intent_path=intent_path)

    target_net = net
    if not target_net:
        try:
            target_net, *_ = pick_default_rail(board, intent)
        except ValueError:
            target_net = intent.rails[0].net if intent.rails else ""

    if not target_net:
        return {
            "net": "",
            "source_refs": [],
            "sink_refs": [],
            "decoupling_cap_refs": [],
            "all_refs": [],
            "nominal_voltage_v": 3.3,
            "max_current_a": None,
            "max_ir_drop_mv": DEFAULT_MAX_IR_DROP_MV,
            "sink_currents": {},
            "sink_weights": {},
            "components": [],
        }

    net_pads = board.pads_on_net(target_net)
    pad_counts: dict[str, int] = {}
    for pad in net_pads:
        if pad.refdes:
            pad_counts[pad.refdes] = pad_counts.get(pad.refdes, 0) + 1
    all_refs = sorted(pad_counts.keys())

    matching = next((r for r in intent.rails if r.net == target_net), None)
    cap_refs = (
        sorted(r for r in matching.decoupling_cap_refs if r in pad_counts)
        if matching is not None
        else []
    )
    cap_set = set(cap_refs)

    try:
        _, src_refs, snk_refs, nom_v, max_i = resolve_rail_inputs(
            board,
            net=target_net,
            intent=intent,
        )
    except ValueError:
        src_refs = (
            [r for r in matching.source_refs if r in pad_counts] if matching is not None else []
        )
        snk_refs = (
            [r for r in matching.load_refs if r in pad_counts and r not in src_refs]
            if matching is not None
            else []
        )
        nom_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        max_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    src_set = set(src_refs)
    snk_set = set(snk_refs)
    sc, sw, dev_powers, max_drop_mv = _extract_intent_extras(
        intent,
        target_net,
        intent_path=intent_path,
        extra_rail_fields=extra_rail_fields,
    )

    inf = intent.analysis.get("inference", {}) if isinstance(intent.analysis, Mapping) else {}
    raw_defaults = inf.get("role_defaults", {}) if isinstance(inf, Mapping) else {}
    net_defaults = raw_defaults.get(target_net) if isinstance(raw_defaults, Mapping) else None
    if not isinstance(net_defaults, Mapping):
        from eprjphys.core.power_draft import populate_rail_role_defaults

        temp_intent = replace(intent, analysis=dict(intent.analysis or {}))
        if matching is None:
            temp_intent = replace(
                temp_intent,
                rails=[
                    *temp_intent.rails,
                    PowerRailIntent(
                        net=target_net,
                        nominal_voltage_v=nom_v,
                        source_refs=list(src_refs),
                        load_refs=list(snk_refs),
                        decoupling_cap_refs=list(cap_refs),
                    ),
                ],
            )
        computed = populate_rail_role_defaults(temp_intent, board, None)
        net_defaults = computed.get(target_net, {})

    est_load_curr = dict(net_defaults.get("load_currents_a") or {})
    est_load_lim = dict(net_defaults.get("load_limits_a") or {})
    est_load_sources = dict(net_defaults.get("load_sources") or {})
    est_load_bases = dict(net_defaults.get("load_bases") or {})
    from eprjphys.core.power_draft import compute_relative_load_weights

    est_weights = compute_relative_load_weights(
        list(snk_refs),
        {**est_load_curr, **sc},
        sw,
    )
    src_roles_meta = dict(net_defaults.get("source_roles") or {})

    components: list[dict[str, Any]] = []
    for ref in all_refs:
        if ref in src_set:
            role = "source"
        elif ref in snk_set:
            role = "sink"
        elif ref in cap_set:
            role = "decoupling"
        else:
            role = "ignore"
        s_meta = src_roles_meta.get(ref) if isinstance(src_roles_meta.get(ref), Mapping) else {}
        components.append(
            {
                "refdes": ref,
                "role": role,
                "pad_count": pad_counts[ref],
                "current_a": quantize_float(sc[ref], PREC_A) if ref in sc else None,
                "estimated_current_a": (
                    quantize_float(est_load_curr[ref], PREC_A)
                    if ref in est_load_curr and est_load_curr[ref] is not None
                    else None
                ),
                "limit_a": (
                    quantize_float(matching.load_limits_a[ref], PREC_A)
                    if matching and ref in matching.load_limits_a
                    else None
                ),
                "estimated_limit_a": (
                    quantize_float(est_load_lim[ref], PREC_A)
                    if ref in est_load_lim and est_load_lim[ref] is not None
                    else None
                ),
                "weight": quantize_float(sw[ref], 4) if ref in sw else None,
                "estimated_weight": (
                    quantize_float(est_weights[ref], 4)
                    if ref in est_weights and est_weights[ref] is not None
                    else 1.0
                ),
                "current_source": est_load_sources.get(ref),
                "current_basis": est_load_bases.get(ref),
                "source_label_zh": s_meta.get("label_zh"),
                "source_rating_a": (
                    quantize_float(s_meta["rating_a"], PREC_A)
                    if s_meta.get("rating_a") is not None
                    else None
                ),
                "source_provenance": (
                    {
                        "source": s_meta.get("source") or "heuristic_default",
                        "basis": s_meta.get("basis") or "",
                    }
                    if s_meta
                    else None
                ),
                "dissipation_w": (
                    quantize_float(dev_powers[ref], PREC_W) if ref in dev_powers else None
                ),
            }
        )

    est_supply_a = net_defaults.get("supply_limit_a")
    return {
        "net": target_net,
        "source_refs": sorted(dict.fromkeys(src_refs)),
        "sink_refs": sorted(dict.fromkeys(snk_refs)),
        "decoupling_cap_refs": cap_refs,
        "all_refs": all_refs,
        "nominal_voltage_v": _q0(nom_v, PREC_V),
        "max_current_a": (
            _q0(max_i, PREC_A) if matching and matching.max_current_a is not None else None
        ),
        "role_source": matching.role_source if matching else "heuristic",
        "supply_limit_a": matching.supply_limit_a if matching else None,
        "estimated_supply_limit_a": (
            _q0(est_supply_a, PREC_A) if est_supply_a is not None else None
        ),
        "supply_source": net_defaults.get("supply_source") or "heuristic_default",
        "supply_basis": net_defaults.get("supply_basis") or "",
        "load_limits_a": dict(matching.load_limits_a) if matching else {},
        "estimated_load_limits_a": {
            k: _q0(v, PREC_A) for k, v in sorted(est_load_lim.items()) if v is not None
        },
        "estimated_load_currents_a": {
            k: _q0(v, PREC_A) for k, v in sorted(est_load_curr.items()) if v is not None
        },
        "estimated_sink_weights": {
            k: _q0(v, 4) for k, v in sorted(est_weights.items()) if v is not None
        },
        "optional_load_refs": list(matching.optional_load_refs) if matching else [],
        "confirmed": bool(matching and matching.confirmed),
        "max_ir_drop_mv": _q0(max_drop_mv, PREC_MV),
        "sink_currents": {k: _q0(v, PREC_A) for k, v in sorted(sc.items())},
        "sink_weights": {k: _q0(v, 4) for k, v in sorted(sw.items())},
        "components": components,
    }


# ---------------------------------------------------------------------------
# 3. Core analysis bundle & joint solver orchestration
# ---------------------------------------------------------------------------


def _prepare_envelope_board(board: BoardGeometry, spec: EnvelopeSpec) -> BoardGeometry:
    """Slice large multilayer boards to target rail copper for auxiliary cut-cell screening."""
    if len(board.copper_layers()) < 6 or (len(board.traces) + len(board.vias)) < 10_000:
        return board
    keep_nets = {spec.net}
    if spec.include_loop_gnd:
        if spec.gnd_net:
            keep_nets.add(spec.gnd_net)
        else:
            keep_nets.update(
                name
                for name, info in board.nets.items()
                if info.is_ground or is_ground_net_name(name)
            )

    def _keep_large_hole(hole: Sequence[tuple[float, float]]) -> bool:
        xs = [pt[0] for pt in hole]
        ys = [pt[1] for pt in hole]
        return (max(xs) - min(xs) > 2.5) or (max(ys) - min(ys) > 2.5)

    polys = [
        CopperPolygon(
            net=p.net,
            layer=p.layer,
            exterior_mm=p.exterior_mm,
            holes_mm=(
                tuple(h for h in p.holes_mm if _keep_large_hole(h))
                if len(p.holes_mm) >= 16
                else p.holes_mm
            ),
        )
        for p in board.polygons
        if p.net in keep_nets
    ]
    return replace(
        board,
        nets={k: v for k, v in board.nets.items() if k in keep_nets},
        polygons=polys,
        traces=[t for t in board.traces if t.net in keep_nets],
        pads=[p for p in board.pads if p.net in keep_nets],
        vias=[v for v in board.vias if v.net in keep_nets],
        components=[],
        silkscreen_texts=[],
        pours=[],
        keepouts=[],
        outline=None,
        layer_id_to_name={},
        parse_warnings=[],
        stackup_detection=None,
        net_classes=[],
        variants=[],
    )


@dataclass(slots=True)
class BoardAnalysisBundle:
    """Combined deterministic physics outputs for one board & target rail."""

    board: BoardGeometry
    target_net: str
    source_refs: list[str]
    sink_refs: list[str]
    voltage_v: float
    current_a: float
    ir_result: DcIr25DResult
    coupled_result: CoupledElectroThermal25DResult | None
    via_report: ViaCheckReport
    return_path_report: BoardReturnPathReport | None
    sink_currents: dict[str, float] | None = None
    sink_weights: dict[str, float] | None = None
    device_powers_w: dict[str, float] | None = None
    loop_ir_result: Any | None = None
    roi_result: Any | None = None
    precheck: dict[str, Any] = field(default_factory=dict)
    layout_intent: PowerIntent | None = field(default=None, repr=False)
    envelope_request: EnvelopeSpec | None = None
    input_sources: dict[str, Any] = field(default_factory=dict, repr=False)
    # Keep the imported revision independent of the assumed stack-up used for the solve.
    source_board: BoardGeometry | None = field(default=None, repr=False)
    _envelope: dict[str, Any] | None = field(default=None, init=False, repr=False)

    @property
    def safe_current_envelope(self) -> dict[str, Any]:
        # Inner what-if/patch loops do not consume the bill. Do the extra
        # factorization once, when a solve or triage surface requests it.
        if self._envelope is None and self.envelope_request is not None:
            env_board = _prepare_envelope_board(self.board, self.envelope_request)
            self._envelope = solve_safe_current_envelope(env_board, self.envelope_request)
        return self._envelope or {}


def _build_device_heat_sources(
    board: BoardGeometry,
    device_powers_w: Mapping[str, float] | None,
) -> list[HeatSourceSpec]:
    """Map `{refdes: watts}` into `HeatSourceSpec` regions over component pads/footprints."""
    if not device_powers_w:
        return []
    copper_layers = board.copper_layers()
    default_layer = copper_layers[0].name if copper_layers else "TopLayer"
    comp_map = {c.refdes: c for c in board.components if c.refdes}

    sources: list[HeatSourceSpec] = []
    for refdes, raw_w in sorted(device_powers_w.items()):
        power_w = float(raw_w)
        if not math.isfinite(power_w) or power_w <= 0.0:
            continue
        pads = [p for p in board.pads if p.refdes == refdes]
        if pads:
            xs = [p.x_mm - 0.5 * p.width_mm for p in pads] + [
                p.x_mm + 0.5 * p.width_mm for p in pads
            ]
            ys = [p.y_mm - 0.5 * p.height_mm for p in pads] + [
                p.y_mm + 0.5 * p.height_mm for p in pads
            ]
            cx = 0.5 * (min(xs) + max(xs))
            cy = 0.5 * (min(ys) + max(ys))
            w = max(max(xs) - min(xs), 1.0)
            h = max(max(ys) - min(ys), 1.0)
            layer = pads[0].layer or default_layer
            sources.append(
                HeatSourceSpec(name=refdes, layer=layer, region=(cx, cy, w, h), power_w=power_w)
            )
        elif refdes in comp_map:
            comp = comp_map[refdes]
            layer = (
                comp.layer
                if any(lyr.name == comp.layer for lyr in copper_layers)
                else default_layer
            )
            sources.append(
                HeatSourceSpec(
                    name=refdes,
                    layer=layer,
                    region=(comp.x_mm, comp.y_mm, 3.0, 3.0),
                    power_w=power_w,
                )
            )
    return sources


def _build_weighted_sink_terminals(
    board: BoardGeometry,
    net: str,
    sink_refs: Sequence[str],
    total_current_a: float,
    *,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
) -> list[TerminalSpec] | None:
    """Build per-pad `TerminalSpec`s honoring per-component `sink_currents` / `sink_weights`."""
    if not sink_currents and not sink_weights:
        return None

    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.net == net and pad.refdes in set(sink_refs):
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
    if not pads_by_ref:
        return None

    ref_currents: dict[str, float] = {}
    if sink_currents:
        assigned_sum = 0.0
        unassigned: list[str] = []
        for ref in sorted(pads_by_ref):
            if ref in sink_currents and float(sink_currents[ref]) > 0.0:
                val = float(sink_currents[ref])
                ref_currents[ref] = val
                assigned_sum += val
            else:
                unassigned.append(ref)
        if unassigned:
            rem = max(0.0, float(total_current_a) - assigned_sum)
            if rem > 0.0:
                weights = {r: max(float((sink_weights or {}).get(r, 1.0)), 0.0) for r in unassigned}
                w_tot = sum(weights.values()) or float(len(unassigned))
                for r in unassigned:
                    w = weights[r] if sum(weights.values()) > 0.0 else 1.0
                    ref_currents[r] = rem * (w / w_tot)
            else:
                # Explicit currents already cover total_current_a; assign tiny positive or skip.
                for r in unassigned:
                    ref_currents[r] = 0.0
    else:
        assert sink_weights is not None
        weights = {r: max(float(sink_weights.get(r, 1.0)), 0.0) for r in sorted(pads_by_ref)}
        w_tot = sum(weights.values())
        if w_tot <= 0.0:
            return None
        for r, w in weights.items():
            ref_currents[r] = float(total_current_a) * (w / w_tot)

    terminals: list[TerminalSpec] = []
    for ref, ref_pads in sorted(pads_by_ref.items()):
        i_ref = ref_currents.get(ref, 0.0)
        if i_ref <= 0.0:
            continue
        per_pad = i_ref / float(len(ref_pads))
        for pad in ref_pads:
            terminals.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=pad.layer,
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=per_pad,
                )
            )
    return terminals or None


def _detect_ground_net(board: BoardGeometry, intent: PowerIntent | None = None) -> str | None:
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    if intent is not None:
        for g in intent.ground_nets:
            if g in copper_nets:
                return g
    for net_name in sorted(copper_nets):
        if is_ground_net_name(net_name):
            return net_name
    return None


def _find_optional_solver_fn(module_candidates: Sequence[str], fn_name: str) -> Any | None:
    for mod_name in module_candidates:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        fn = getattr(mod, fn_name, None)
        if callable(fn):
            return fn
    return None


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


def _serialize_optional_solver_result(obj: Any) -> dict[str, Any] | None:
    """Convert optional Loop IR / ROI solver dataclasses or dicts to JSON-safe summary dicts."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return dict(obj)
    to_summary = getattr(obj, "to_summary_dict", None)
    if callable(to_summary):
        summary = to_summary()
        if isinstance(summary, Mapping):
            return dict(summary)
    out: dict[str, Any] = {}
    for attr in (
        "power_net",
        "gnd_net",
        "power_drop_mv",
        "gnd_bounce_mv",
        "loop_drop_mv",
        "max_power_drop_mv",
        "max_gnd_bounce_mv",
        "max_loop_drop_mv",
        "worst_loop_drop_mv",
        "effective_v_min_v",
        "min_effective_voltage_v",
        "per_component_v_eff",
        "component_voltages",
        "roi_count",
        "dx_fine_mm",
        "coarse_max_drop_mv",
        "refined_max_drop_mv",
        "coarse_peak_j_a_per_mm2",
        "refined_peak_j_a_per_mm2",
        "correction_mv",
        "hotspots",
        "regions",
    ):
        val = getattr(obj, attr, None)
        if val is None:
            continue
        if isinstance(val, (int, float)):
            if math.isfinite(float(val)):
                out[attr] = _q0(float(val), 4)
        elif isinstance(val, (str, bool)):
            out[attr] = val
        elif isinstance(val, Mapping):
            clean_map: dict[str, Any] = {}
            for mk, mv in val.items():
                if isinstance(mv, (int, float)) and math.isfinite(float(mv)):
                    clean_map[str(mk)] = _q0(float(mv), 4)
                elif isinstance(mv, (str, bool)):
                    clean_map[str(mk)] = mv
                elif dataclasses.is_dataclass(mv):
                    clean_map[str(mk)] = dataclasses.asdict(mv)
            out[attr] = clean_map
        elif isinstance(val, (list, tuple)):
            items: list[Any] = []
            for el in val[:20]:
                if isinstance(el, Mapping):
                    items.append(dict(el))
                elif dataclasses.is_dataclass(el):
                    items.append(dataclasses.asdict(el))
                elif isinstance(el, (str, int, float, bool)):
                    items.append(el)
            out[attr] = items
    return out or None


def _extract_loop_drop_mv(loop_ir_result: Any) -> float | None:
    if loop_ir_result is None:
        return None
    if isinstance(loop_ir_result, Mapping):
        for key in ("loop_drop_mv", "max_loop_drop_mv", "worst_loop_drop_mv"):
            if loop_ir_result.get(key) is not None:
                return float(loop_ir_result[key])
        return None
    for attr in ("loop_drop_mv", "max_loop_drop_mv", "worst_loop_drop_mv"):
        val = getattr(loop_ir_result, attr, None)
        if val is not None:
            return float(val)
    return None


def _run_loop_ir_if_requested(
    board: BoardGeometry,
    target_net: str,
    *,
    ir_res: DcIr25DResult,
    source_refs: list[str],
    sink_refs: list[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    ambient_temp_c: float,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    sink_currents: dict[str, float] | None = None,
    sink_weights: dict[str, float] | None = None,
    max_grid_cells: int = 500_000,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    adaptive_kwargs: Mapping[str, Any] | None = None,
) -> Any | None:
    """Invoke `@solver`'s `solve_loop_ir_from_board` if present, else compute a clean fallback."""
    loop_fn = _find_optional_solver_fn(
        ("eprjphys.solvers", "eprjphys.solvers.loop_ir", "eprjphys.solvers.dc_ir_25d"),
        "solve_loop_ir_from_board",
    )
    extra = dict(adaptive_kwargs or {})
    if refine_hotspots:
        extra["refine_hotspots"] = True
    if roi_dx_mm is not None:
        extra["roi_dx_mm"] = float(roi_dx_mm)
    resolved_gnd = gnd_net or _detect_ground_net(board, intent)
    if loop_fn is not None:
        try:
            return _call_with_supported_kwargs(
                loop_fn,
                board,
                target_net,
                gnd_net=resolved_gnd,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=voltage_v,
                total_current_a=current_a,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                dx_mm=dx_mm,
                dy_mm=dx_mm,
                temp_c=ambient_temp_c,
                max_grid_cells=max_grid_cells,
                auto_coarsen=True,
                ignore_disconnected_sinks=True,
                **extra,
            )
        except Exception:
            pass

    # Clean fallback before @solver's solve_loop_ir_from_board merges:
    # solve GND return plane from source_refs' GND pads (0V) to sink_refs' GND pads.
    power_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
    if not resolved_gnd:
        return {
            "power_net": target_net,
            "gnd_net": None,
            "power_drop_mv": _q0(power_drop_mv, PREC_MV),
            "gnd_bounce_mv": 0.0,
            "loop_drop_mv": _q0(power_drop_mv, PREC_MV),
            "min_effective_voltage_v": _q0(voltage_v - power_drop_mv * 1e-3, 5),
        }

    gnd_pad_refs = {p.refdes for p in board.pads_on_net(resolved_gnd) if p.refdes}
    gnd_src = [r for r in source_refs if r in gnd_pad_refs]
    gnd_snk = [r for r in sink_refs if r in gnd_pad_refs and r not in gnd_src]
    if not gnd_src or not gnd_snk:
        return {
            "power_net": target_net,
            "gnd_net": resolved_gnd,
            "power_drop_mv": _q0(power_drop_mv, PREC_MV),
            "gnd_bounce_mv": 0.0,
            "loop_drop_mv": _q0(power_drop_mv, PREC_MV),
            "min_effective_voltage_v": _q0(voltage_v - power_drop_mv * 1e-3, 5),
        }

    try:
        gnd_ir = solve_dc_ir_from_board(
            board,
            resolved_gnd,
            source_refs=gnd_src,
            sink_refs=gnd_snk,
            v_source=0.0,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=10,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=True,
            **extra,
        )
        gnd_bounce_mv = float(gnd_ir.max_ir_drop_v) * 1.0e3
    except Exception:
        gnd_bounce_mv = 0.0

    loop_drop_mv = power_drop_mv + gnd_bounce_mv
    return {
        "power_net": target_net,
        "gnd_net": resolved_gnd,
        "power_drop_mv": _q0(power_drop_mv, PREC_MV),
        "gnd_bounce_mv": _q0(gnd_bounce_mv, PREC_MV),
        "loop_drop_mv": _q0(loop_drop_mv, PREC_MV),
        "min_effective_voltage_v": _q0(voltage_v - loop_drop_mv * 1e-3, 5),
    }


def _run_roi_refinement_if_requested(
    board: BoardGeometry,
    target_net: str,
    *,
    ir_res: DcIr25DResult,
    source_refs: list[str],
    sink_refs: list[str],
    voltage_v: float,
    current_a: float,
    roi_dx_mm: float | None = None,
    ambient_temp_c: float = 25.0,
) -> Any | None:
    roi_fn = _find_optional_solver_fn(
        (
            "eprjphys.solvers",
            "eprjphys.solvers.roi_zoom",
            "eprjphys.solvers.dc_ir_25d",
            "eprjphys.solvers.roi_refinement",
        ),
        "solve_roi_refined_ir",
    )
    if roi_fn is None:
        return None
    try:
        return _call_with_supported_kwargs(
            roi_fn,
            board,
            target_net,
            coarse_result=ir_res,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_fine_mm=roi_dx_mm,
            roi_dx_mm=roi_dx_mm,
            temp_c=ambient_temp_c,
        )
    except Exception:
        return None


def run_board_analysis(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    dc_grid_origin_mm: tuple[float, float] | None = None,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    force_refresh: bool = False,
    analysis_mode: str = "auto",
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    dc_plan: DCPrecheck | None = None,
) -> BoardAnalysisBundle:
    """Run deterministic 2.5D DC IR + Via + optional Thermal / Return-Path / Loop / ROI analysis."""
    _study_t0_ns = time.perf_counter_ns()
    _envelope_max_grid_cells = max_grid_cells
    _perf_budget = current_performance_budget()
    if _perf_budget is not None and max_grid_cells == 500_000:
        max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
    board = _ensure_board(board_or_path, force_refresh=force_refresh)
    if (
        _perf_budget is not None
        and _envelope_max_grid_cells == 500_000
        and len(board.copper_layers()) >= 6
    ):
        _envelope_max_grid_cells = min(_envelope_max_grid_cells, 12_000)
    path = None if isinstance(board_or_path, BoardGeometry) else Path(board_or_path)
    resolved_intent = intent
    if resolved_intent is None and intent_path is not None:
        resolved_intent, _ = _safe_load_power_intent(intent_path)
    supplied_intent = resolved_intent
    has_explicit_endpoints = bool(source_refs) and bool(sink_refs)
    if resolved_intent is None:
        resolved_intent = draft_project_intent(board, path)
    elif not has_explicit_endpoints or (net is None and not resolved_intent.rails):
        target_rail = resolved_intent.get_rail(net) if net else None
        if not resolved_intent.rails or (net and target_rail is None):
            draft = draft_project_intent(board, path)
            resolved_intent = replace(
                resolved_intent, rails=[r for r in draft.rails if net is None or r.net == net]
            )
        elif target_rail is not None:
            if not target_rail.confirmed and (
                not target_rail.source_refs or not target_rail.load_refs
            ):
                resolved_intent = complete_rail_roles(
                    resolved_intent, draft_project_intent(board, path)
                )
        elif any(
            not r.confirmed and (not r.source_refs or not r.load_refs)
            for r in resolved_intent.rails
        ):
            resolved_intent = complete_rail_roles(
                resolved_intent, draft_project_intent(board, path)
            )

    requested_temp = ambient_temp_c
    if ambient_temp_c is None:
        ambient_temp_c = resolved_intent.ambient_temp_c
    effective_preset = stackup_preset or resolved_intent.stackup_preset
    source_board = board
    if effective_preset:
        board = apply_stackup_preset(board, effective_preset)

    target_net, srcs, snks, v_src, i_tot = resolve_rail_inputs(
        board,
        net=net,
        intent=resolved_intent,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
    )

    intent_sc, intent_sw, intent_dev_w, _ = _extract_intent_extras(
        resolved_intent,
        target_net,
        intent_path=intent_path,
    )
    if sink_currents is not None or sink_weights is not None:
        # An explicit distribution replaces the file's distribution as a unit. An inherited
        # absolute current would otherwise silently override newly supplied weights.
        eff_sink_currents = _clean_float_map(sink_currents)
        eff_sink_weights = _clean_float_map(sink_weights)
    elif current_a is not None and intent_sc and set(snks) <= intent_sc.keys():
        total = sum(intent_sc.values())
        if total <= 0:
            raise ValueError("Cannot scale an empty intent current distribution.")
        eff_sink_currents = {ref: val * current_a / total for ref, val in intent_sc.items()}
        eff_sink_weights = {}
    else:
        eff_sink_currents, eff_sink_weights = intent_sc, intent_sw
    eff_dev_powers = dict(intent_dev_w)
    if device_powers_w:
        eff_dev_powers.update(_clean_float_map(device_powers_w))

    if drop_pct is not None:
        drop_pct = screening_options({"drop_pct": drop_pct})["drop_pct"]
    plan = dc_plan or resolve_precheck(
        resolved_intent.get_rail(target_net),
        voltage_v=v_src,
        current_a=current_a,
        sink_currents=eff_sink_currents,
        sink_weights=eff_sink_weights,
        temp_c=ambient_temp_c,
        voltage_override=voltage_v is not None,
        source_refs=srcs,
        sink_refs=snks,
        sink_override=bool(sink_refs),
        source_override=bool(source_refs),
        loads_override=sink_currents is not None or sink_weights is not None,
        mode=analysis_mode,
        budget_mv=max_ir_drop_mv,
        warn_pct=drop_pct,
    )
    policy = EnvelopePolicy.from_options(
        resolved_intent.analysis.get("safe_current_envelope") or {},
        {
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        },
    )
    request = envelope_spec(
        board,
        resolved_intent.get_rail(target_net),
        plan,
        net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        sink_currents=eff_sink_currents,
        sink_weights=eff_sink_weights,
        policy=policy,
        dx_mm=dx_mm,
        nominal_currents=nominal_loads(resolved_intent.analysis, target_net),
        max_grid_cells=_envelope_max_grid_cells,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
    )
    i_tot = plan.excitation_a
    eff_sink_currents = plan.scaled_currents(eff_sink_currents)

    adaptive = dc_options(roi_bc_mode, calibrate_vias, port_radius_mm)
    roi_zoom = roi_zoom or roi_bc_mode == "schur"
    dc_sig = inspect.signature(solve_dc_ir_from_board).parameters
    th_sig = inspect.signature(solve_coupled_electro_thermal_from_board).parameters
    solver_handles_weights = "sink_currents" in dc_sig or "sink_weights" in dc_sig

    weighted_sinks: list[TerminalSpec] | None = None
    if (eff_sink_currents or eff_sink_weights) and not solver_handles_weights:
        weighted_sinks = _build_weighted_sink_terminals(
            board,
            target_net,
            snks,
            i_tot,
            sink_currents=eff_sink_currents or None,
            sink_weights=eff_sink_weights or None,
        )

    coupled_res: CoupledElectroThermal25DResult | None = None
    auto_ignore_disconnected = True
    if dc_grid_origin_mm is not None and (coupled or discretization is not None):
        raise ValueError("A shared thermal or prebuilt grid already sets the sampling positions.")
    if isinstance(discretization, CachedDiscretization):
        if (dx_mm, max_grid_cells) != (
            discretization.requested_dx_mm, discretization.max_grid_cells
        ):
            raise ValueError("Incompatible analysis grid budget or spacing.")
        discretization.check_board(board)
        discretization = discretization.power_grid(target_net, coupled)
    # An explicit lattice has already resolved any coarsening. The core solver
    # rejects re-coarsening because it would invalidate the cached topology.

    if coupled:
        solver_handles_dev_powers = "device_powers" in th_sig
        heat_sources = (
            () if solver_handles_dev_powers else _build_device_heat_sources(board, eff_dev_powers)
        )
        th_kwargs: dict[str, Any] = {
            "source_refs": srcs,
            "sink_refs": [] if weighted_sinks is not None else snks,
            "sinks": weighted_sinks,
            "v_source": v_src,
            "total_current_a": i_tot,
            "dx_mm": dx_mm,
            "dy_mm": dx_mm,
            "ambient_temp_c": ambient_temp_c,
            "heat_sources": heat_sources,
            "top_n_hotspots": top_n,
            "max_grid_cells": max_grid_cells,
            "auto_coarsen": discretization is None,
            "discretization": discretization,
            "ignore_disconnected_sinks": auto_ignore_disconnected,
        }
        if eff_sink_currents and "sink_currents" in th_sig:
            th_kwargs["sink_currents"] = eff_sink_currents
        if eff_sink_weights and "sink_weights" in th_sig:
            th_kwargs["sink_weights"] = eff_sink_weights
        if eff_dev_powers and solver_handles_dev_powers:
            th_kwargs["device_powers"] = eff_dev_powers
        if resolved_intent is not None and "intent" in th_sig:
            th_kwargs["intent"] = resolved_intent
        th_kwargs.update(adaptive)
        if roi_zoom and "refine_hotspots" in th_sig:
            th_kwargs["refine_hotspots"] = True
        if roi_dx_mm is not None and "roi_dx_mm" in th_sig:
            th_kwargs["roi_dx_mm"] = float(roi_dx_mm)

        coupled_res = _call_with_supported_kwargs(
            solve_coupled_electro_thermal_from_board,
            board,
            target_net,
            **th_kwargs,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        dc_kwargs: dict[str, Any] = {
            "source_refs": srcs,
            "sink_refs": [] if weighted_sinks is not None else snks,
            "sinks": weighted_sinks,
            "v_source": v_src,
            "total_current_a": i_tot,
            "dx_mm": dx_mm,
            "dy_mm": dx_mm,
            "temp_c": ambient_temp_c,
            "top_n_hotspots": top_n,
            "max_grid_cells": max_grid_cells,
            "auto_coarsen": discretization is None,
            "discretization": discretization,
            "ignore_disconnected_sinks": auto_ignore_disconnected,
        }
        if dc_grid_origin_mm is not None:
            dc_kwargs["grid_origin_mm"] = dc_grid_origin_mm
        if eff_sink_currents and "sink_currents" in dc_sig:
            dc_kwargs["sink_currents"] = eff_sink_currents
        if eff_sink_weights and "sink_weights" in dc_sig:
            dc_kwargs["sink_weights"] = eff_sink_weights
        dc_kwargs.update(adaptive)
        if roi_zoom and "refine_hotspots" in dc_sig:
            dc_kwargs["refine_hotspots"] = True
        if roi_dx_mm is not None and "roi_dx_mm" in dc_sig:
            dc_kwargs["roi_dx_mm"] = float(roi_dx_mm)

        ir_res = _call_with_supported_kwargs(
            solve_dc_ir_from_board,
            board,
            target_net,
            **dc_kwargs,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=top_n,
        )

    rp_rep = None if skip_return_path else scan_board_return_paths(board)

    loop_res = None
    if include_loop_gnd:
        loop_res = _run_loop_ir_if_requested(
            board,
            target_net,
            ir_res=ir_res,
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=v_src,
            current_a=i_tot,
            dx_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            gnd_net=gnd_net,
            intent=resolved_intent,
            sink_currents=eff_sink_currents or None,
            sink_weights=eff_sink_weights or None,
            max_grid_cells=max_grid_cells,
            refine_hotspots=roi_zoom,
            roi_dx_mm=roi_dx_mm,
            adaptive_kwargs=adaptive,
        )

    roi_res = None
    if roi_zoom:
        roi_res = getattr(ir_res, "roi_refinement", None)
        if roi_res is None:
            roi_res = _run_roi_refinement_if_requested(
                board,
                target_net,
                ir_res=ir_res,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=v_src,
                current_a=i_tot,
                roi_dx_mm=roi_dx_mm,
                ambient_temp_c=ambient_temp_c,
            )

    with contextlib.suppress(Exception):
        from eprjphys.core.telemetry import bucket_count, bucket_rss_mb, get_telemetry_tracker

        _study_ms = max(0.0, (time.perf_counter_ns() - _study_t0_ns) / 1_000_000.0)
        solver_backend = str(getattr(ir_res, "solver_backend", "") or "fem_25d")
        get_telemetry_tracker().track(
            "solver.study",
            surface="solver",
            properties={
                "study": "board_analysis",
                "solver_backend": solver_backend,
                "coupled": bool(coupled),
                "roi_zoom": bool(roi_zoom),
                "include_loop_gnd": bool(include_loop_gnd),
                "skip_return_path": bool(skip_return_path),
                "analysis_mode": str(analysis_mode or "auto"),
                "layers_bucket": bucket_count(len(board.layers)),
                "nets_bucket": bucket_count(len(board.nets)),
                "peak_rss_mb_bucket": bucket_rss_mb(),
            },
            duration_ms=_study_ms,
            status="ok",
        )

    return BoardAnalysisBundle(
        board=board,
        target_net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        voltage_v=v_src,
        current_a=i_tot,
        ir_result=ir_res,
        coupled_result=coupled_res,
        via_report=via_rep,
        return_path_report=rp_rep,
        sink_currents=eff_sink_currents or None,
        sink_weights=eff_sink_weights or None,
        device_powers_w=eff_dev_powers or None,
        loop_ir_result=loop_res,
        roi_result=roi_res,
        layout_intent=resolved_intent,
        source_board=source_board if effective_preset else None,
        input_sources=rail_origins(
            supplied_intent or resolved_intent, target_net, srcs, snks,
            dict(net=net, voltage_v=voltage_v, current_a=current_a, source_refs=source_refs,
                 sink_refs=sink_refs, sink_currents=sink_currents, sink_weights=sink_weights,
                 ambient_temp_c=requested_temp, stackup_preset=stackup_preset),
            from_file=intent_path is not None,
        ),
        envelope_request=request,
        precheck=plan.result(
            coupled_res.cold_dc if coupled_res else dc_reference(ir_res), coupled=coupled
        ),
    )


analyze_board = run_board_analysis


# ---------------------------------------------------------------------------
# 4. What-If virtual via injection (in-memory only, zero disk mutation)
# ---------------------------------------------------------------------------


def _default_via_span(board: BoardGeometry) -> tuple[str, str]:
    layers = board.copper_layers()
    if len(layers) >= 2:
        return layers[0].name, layers[-1].name
    if len(layers) == 1:
        return layers[0].name, layers[0].name
    return "TopLayer", "BottomLayer"


def inject_virtual_vias(
    board: BoardGeometry,
    candidate_vias: Sequence[Mapping[str, Any] | AdditivePatch | Via],
    *,
    default_net: str | None = None,
) -> tuple[BoardGeometry, list[Via]]:
    """Return an in-memory copy of `board` with `candidate_vias` appended (no disk mutation)."""
    default_start, default_end = _default_via_span(board)
    injected: list[Via] = []

    for item in candidate_vias:
        if isinstance(item, Via):
            injected.append(item)
            continue
        if isinstance(item, AdditivePatch):
            if item.kind not in {
                PatchKind.ADD_CURRENT_VIA,
                PatchKind.ADD_THERMAL_VIA,
                PatchKind.ADD_STITCHING_VIA,
            }:
                continue
            p = item.params
            drill = float(p.get("drill_mm", 0.3))
            pad = float(p.get("pad_mm", max(drill * 2.0, 0.5)))
            injected.append(
                Via(
                    net=item.net or default_net or "",
                    x_mm=float(p["x_mm"]),
                    y_mm=float(p["y_mm"]),
                    drill_mm=drill,
                    pad_mm=pad,
                    start_layer=str(p.get("start_layer") or default_start),
                    end_layer=str(p.get("end_layer") or default_end),
                )
            )
            continue
        if isinstance(item, Mapping):
            if item.get("x_mm") is not None and item.get("y_mm") is not None:
                x_mm = float(item["x_mm"])
                y_mm = float(item["y_mm"])
            elif item.get("x_mil") is not None and item.get("y_mil") is not None:
                x_mm = float(item["x_mil"]) * MIL_TO_MM
                y_mm = float(item["y_mil"]) * MIL_TO_MM
            else:
                raise ValueError(
                    "Each candidate via must provide either (x_mm, y_mm) or (x_mil, y_mil)."
                )
            if item.get("drill_mm") is not None:
                drill_mm = float(item["drill_mm"])
            elif item.get("hole_mil") is not None:
                drill_mm = float(item["hole_mil"]) * MIL_TO_MM
            else:
                drill_mm = 0.3
            if item.get("pad_mm") is not None:
                pad_mm = float(item["pad_mm"])
            elif item.get("diameter_mil") is not None:
                pad_mm = float(item["diameter_mil"]) * MIL_TO_MM
            else:
                pad_mm = max(drill_mm * 2.0, 0.5)
            net_name = str(item.get("net") or default_net or "").strip()
            start_layer = str(item.get("start_layer") or default_start)
            end_layer = str(item.get("end_layer") or default_end)
            injected.append(
                Via(
                    net=net_name,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    drill_mm=drill_mm,
                    pad_mm=pad_mm,
                    start_layer=start_layer,
                    end_layer=end_layer,
                )
            )
            continue
        raise TypeError(f"Unsupported candidate via spec: {type(item)!r}")

    cloned = BoardGeometry(
        name=board.name,
        source_eda=board.source_eda,
        stackup=list(board.stackup),
        nets=dict(board.nets),
        polygons=list(board.polygons),
        traces=list(board.traces),
        vias=[*board.vias, *injected],
        pads=list(board.pads),
        keepouts=list(board.keepouts),
        components=list(board.components),
        net_classes=list(board.net_classes),
        variants=list(board.variants),
        outline=board.outline,
        pours=list(board.pours),
        layer_id_to_name=dict(board.layer_id_to_name),
        parse_warnings=list(board.parse_warnings),
        design_rules=board.design_rules,
    )
    return cloned, injected


def _comparison_origin(before, coupled):
    """Match the reference DC lattice across crops. Thermal grids cover the full board."""
    if coupled or not isinstance(before, BoardAnalysisBundle):
        return None
    lower = dc_grid(before.ir_result).get("grid_lower_mm")
    return tuple(lower) if lower else None


def _trial_values(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    return {
        "source_refs": sorted(bundle.source_refs), "sink_refs": sorted(bundle.sink_refs),
        "sink_currents": bundle.sink_currents, "sink_weights": bundle.sink_weights,
        "ambient_temp_c": bundle.precheck.get("copper_temp_c"),
        "coupled": bundle.coupled_result is not None,
        "device_powers_w": bundle.device_powers_w if bundle.coupled_result else None,
        "current_a": bundle.current_a, "voltage_v": bundle.voltage_v,
        **dc_grid(bundle.ir_result), "stackup_preset": bundle.board.stackup_preset,
        "mesh_check": "local_roi" if getattr(bundle.roi_result, "rois", ()) else "unchecked",
        "return_path_checked": bundle.return_path_report is not None,
        "loop_drop_computed": bundle.loop_ir_result is not None,
        "skipped_sinks": sorted(bundle.ir_result.skipped_sinks),
    }


def _trial_conditions(bundle, requested_dx_mm, *, kind="virtual_prediction", geometry="skipped"):
    """Record effective inputs, without copying local paths into the report."""
    origins = bundle.input_sources
    ir = bundle.ir_result
    refined = bool(getattr(bundle.roi_result, "rois", ()))
    reasons = []
    if not origins.get("rail_confirmed"):
        reasons.append("unconfirmed_rail")
    if ir.skipped_sinks:
        reasons.append("skipped_sinks")
    if bundle.precheck.get("mode") == "normalized":
        reasons.append("normalized_unit_current")
    evidence = evidence_summary(
        kind, sources=parameter_sources(origins), requested_dx_mm=requested_dx_mm,
        effective_dx_mm=ir.dx_mm, refined=refined, geometry=geometry, reasons=reasons,
        numerical={"balance_passed": ir.balance.passed if ir.balance else None},
    )
    return {
        "evaluation_kind": kind, "board_modified_on_disk": False,
        "input_sources": origins, "evidence_summary": evidence,
        "review_required": evidence["requires_engineering_review"],
        "review_reasons": reasons,
        "trial_conditions": _trial_values(bundle),
    }


def _bundle_metrics_dict(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    ir = bundle.ir_result
    max_drop_mv = float(ir.max_ir_drop_v) * 1.0e3
    min_v = float(ir.reference_voltage_v - ir.max_ir_drop_v)
    peak_t = (
        quantize_float(bundle.coupled_result.peak_temp_c, PREC_TEMP_C)
        if bundle.coupled_result is not None
        else None
    )
    peak_tr = (
        quantize_float(bundle.coupled_result.peak_temp_rise_c, PREC_TEMP_C)
        if bundle.coupled_result is not None
        else None
    )
    loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)
    out: dict[str, Any] = {
        "max_drop_mv": _q0(max_drop_mv, PREC_MV),
        "min_voltage_v": _q0(min_v, 5),
        "peak_j_a_per_mm2": _q0(ir.peak_current_density_a_per_mm2, PREC_J),
        "peak_temp_c": peak_t,
        "peak_temp_rise_c": peak_tr,
        "overloaded_vias_count": int(bundle.via_report.overloaded_count),
        "warning_vias_count": int(bundle.via_report.warning_count),
        "via_max_utilization": _q0(bundle.via_report.max_utilization, PREC_RATIO),
        "split_crossings_count": (
            len(bundle.return_path_report.crossings) if bundle.return_path_report is not None else 0
        ),
    }
    if loop_mv is not None:
        out["loop_drop_mv"] = _q0(loop_mv, PREC_MV)
    return out


def _compute_delta_metrics(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    b_drop = float(before.get("max_drop_mv", 0.0) or 0.0)
    a_drop = float(after.get("max_drop_mv", 0.0) or 0.0)
    d_drop = a_drop - b_drop
    d_drop_pct = (d_drop / b_drop * 100.0) if abs(b_drop) > 1e-9 else 0.0

    b_j = float(before.get("peak_j_a_per_mm2", 0.0) or 0.0)
    a_j = float(after.get("peak_j_a_per_mm2", 0.0) or 0.0)
    d_j = a_j - b_j

    b_ov = int(before.get("overloaded_vias_count", 0) or 0)
    a_ov = int(after.get("overloaded_vias_count", 0) or 0)

    b_rp = int(before.get("split_crossings_count", 0) or 0)
    a_rp = int(after.get("split_crossings_count", 0) or 0)

    delta: dict[str, Any] = {
        "max_drop_mv": _q0(d_drop, PREC_MV),
        "max_drop_pct": _q0(d_drop_pct, PREC_PCT),
        "peak_j_a_per_mm2": _q0(d_j, PREC_J),
        "overloaded_vias_count": a_ov - b_ov,
        "split_crossings_count": a_rp - b_rp,
    }
    if before.get("peak_temp_c") is not None and after.get("peak_temp_c") is not None:
        delta["peak_temp_c"] = _q0(
            float(after["peak_temp_c"]) - float(before["peak_temp_c"]), PREC_TEMP_C
        )
    if before.get("loop_drop_mv") is not None and after.get("loop_drop_mv") is not None:
        delta["loop_drop_mv"] = _q0(
            float(after["loop_drop_mv"]) - float(before["loop_drop_mv"]), PREC_MV
        )
    return delta


def _coerce_what_if_patch(
    item: AdditivePatch | Mapping[str, Any],
    *,
    default_net: str,
    default_layer: str,
    index: int,
) -> AdditivePatch:
    """Normalize an `AdditivePatch` or dict payload into an `AdditivePatch` for virtual apply."""
    if isinstance(item, AdditivePatch):
        if item.net or not default_net:
            return item
        return AdditivePatch(
            patch_id=item.patch_id,
            kind=item.kind,
            net=default_net,
            layer=item.layer or default_layer,
            params=dict(item.params),
            rationale=item.rationale,
            fallback_advice=item.fallback_advice,
        )
    if not isinstance(item, Mapping):
        raise TypeError(f"Unsupported candidate patch spec: {type(item)!r}")

    raw_kind = str(item.get("kind") or "").strip().lower()
    if not raw_kind:
        raise ValueError("Candidate patch dict must specify 'kind'.")
    try:
        kind = PatchKind(raw_kind)
    except ValueError as exc:
        raise ValueError(f"Unsupported candidate patch kind: {raw_kind!r}") from exc

    params: dict[str, Any] = (
        dict(item["params"]) if isinstance(item.get("params"), Mapping) else {}
    )
    for key in (
        "routes_mm",
        "trace_index",
        "clearances_mm",
        "segment_count",
        "start_mm",
        "end_mm",
        "x_mm",
        "y_mm",
        "target_width_mm",
        "new_width_mm",
        "width_mm",
        "current_width_mm",
        "drill_mm",
        "pad_mm",
        "start_layer",
        "end_layer",
    ):
        if key not in params and item.get(key) is not None:
            params[key] = item[key]

    if "x_mm" not in params and item.get("x_mil") is not None:
        params["x_mm"] = float(item["x_mil"]) * MIL_TO_MM
    if "y_mm" not in params and item.get("y_mil") is not None:
        params["y_mm"] = float(item["y_mil"]) * MIL_TO_MM
    if "drill_mm" not in params and item.get("hole_mil") is not None:
        params["drill_mm"] = float(item["hole_mil"]) * MIL_TO_MM
    if "pad_mm" not in params and item.get("diameter_mil") is not None:
        params["pad_mm"] = float(item["diameter_mil"]) * MIL_TO_MM
    if (
        "target_width_mm" not in params
        and "new_width_mm" not in params
        and "width_mm" not in params
        and item.get("target_width_mil") is not None
    ):
        params["target_width_mm"] = float(item["target_width_mil"]) * MIL_TO_MM

    if "start_mm" not in params and isinstance(item.get("start_mil"), (list, tuple)):
        sm = item["start_mil"]
        if len(sm) == 2:
            params["start_mm"] = (float(sm[0]) * MIL_TO_MM, float(sm[1]) * MIL_TO_MM)
    if "end_mm" not in params and isinstance(item.get("end_mil"), (list, tuple)):
        em = item["end_mil"]
        if len(em) == 2:
            params["end_mm"] = (float(em[0]) * MIL_TO_MM, float(em[1]) * MIL_TO_MM)

    return AdditivePatch(
        patch_id=str(item.get("patch_id") or f"whatif_patch_{index}"),
        kind=kind,
        net=str(item.get("net") or default_net).strip(),
        layer=str(item.get("layer") or default_layer).strip(),
        params=params,
        rationale=str(item.get("rationale") or ""),
    )


@dataclass(slots=True)
class WhatIfResult:
    before_bundle: BoardAnalysisBundle
    after_bundle: BoardAnalysisBundle
    injected_vias: list[Via]
    before_metrics: dict[str, Any]
    after_metrics: dict[str, Any]
    delta_metrics: dict[str, Any]
    applied_patches_count: int = 0
    widened_traces_count: int = 0
    patch_summary: VirtualPatchSummary | None = None
    preview: dict[str, Any] | None = None
    conditions: dict[str, Any] | None = None
    pdn_preview: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "board_name": self.before_bundle.board.name,
            "net": self.before_bundle.target_net,
            "injected_vias_count": len(self.injected_vias),
            "injected_vias": [
                {
                    "net": v.net,
                    "x_mm": _q0(v.x_mm, PREC_MM),
                    "y_mm": _q0(v.y_mm, PREC_MM),
                    "drill_mm": _q0(v.drill_mm, PREC_MM),
                    "pad_mm": _q0(v.pad_mm, PREC_MM),
                    "start_layer": v.start_layer,
                    "end_layer": v.end_layer,
                }
                for v in self.injected_vias
            ],
            "applied_patches_count": int(self.applied_patches_count),
            "widened_traces_count": int(self.widened_traces_count),
            "before": dict(self.before_metrics),
            "after": dict(self.after_metrics),
            "delta": dict(self.delta_metrics),
        }
        if self.patch_summary is not None:
            out["applied_patch_ids"] = list(self.patch_summary.applied_patch_ids)
            out["added_straps"] = self.patch_summary.added_straps
            out["added_route_segments"] = self.patch_summary.added_route_segments
            if self.patch_summary.skipped_patches:
                out["skipped_patches"] = [
                    {"patch_id": pid, "reason": reason}
                    for pid, reason in self.patch_summary.skipped_patches
                ]
        if self.preview is not None:
            out["preview"] = self.preview
            out.update(self.conditions or {})
            skipped = [*self.preview["rejected"], *out.get("skipped_patches", [])]
            out["skipped_patches"] = skipped
            out["requested_count"] = self.preview["requested"]
            out["skipped_patches_count"] = len(skipped)
            out["complete"] = not skipped and (
                self.applied_patches_count == self.preview["requested"]
            )
            out["status"] = "complete" if out["complete"] else (
                "partial" if self.applied_patches_count else "blocked"
            )
            out["whatif_status"] = {
                "complete": "all_applied", "partial": "partial_applied", "blocked": "none_applied",
            }[out["status"]]
            out.update(compare_metrics(self.before_metrics, self.after_metrics))
            if self.pdn_preview:
                out["pdn_preview"] = self.pdn_preview
                out["metrics_comparison"].update(self.pdn_preview["metrics_comparison"])
                for k in ("improved_metrics", "degraded_metrics"):
                    out[k].extend(self.pdn_preview[k])
            reasons = list(out.get("review_reasons", []))
            if out["degraded_metrics"]:
                reasons.append("metric_regression")
            if not out["complete"]:
                reasons.append("incomplete_preview")
            if self.preview["legacy_vias_unchecked"]:
                reasons.append("unchecked_legacy_vias")
            evidence = out["evidence_summary"]
            geometry = {"complete": "pass", "partial": "partial", "blocked": "fail"}[out["status"]]
            if self.preview["legacy_vias_unchecked"]:
                geometry = "skipped" if not self.preview["patches"] else "partial"
            evidence["evidence_levels"]["geometric_check"] = geometry
            evidence["skipped_or_blocked"] = {"skipped_count": len(skipped)}
            evidence["unconfirmed_assumptions"] = list(dict.fromkeys(
                [*evidence["unconfirmed_assumptions"], *reasons]
            ))
            if reasons or evidence["review_items"]:
                evidence.update(
                    requires_engineering_review=True, physical_confidence="review_required"
                )
            out.update(
                review_required=evidence["requires_engineering_review"], review_reasons=reasons
            )
        return out


def run_what_if(
    board_or_path: BoardGeometry | Path | str,
    candidate_vias: Sequence[Mapping[str, Any] | AdditivePatch | Via] = (),
    *,
    discretization: BoardDiscretization | None = None,
    candidate_patches: Sequence[AdditivePatch | Mapping[str, Any]] | None = None,
    geometry_requests: Sequence[Mapping[str, Any]] | None = None,
    catalog: Mapping[str, Any] | None = None,
    include_pdn_preview: bool = False,
    pdn: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    baseline_bundle: BoardAnalysisBundle | None = None,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = True,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
) -> WhatIfResult:
    """Apply candidate vias/patches to an in-memory copy of `BoardGeometry` and compare."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None and max_grid_cells == 500_000:
        max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
    if baseline_bundle is None:
        # The virtual board below must always get a freshly built graph.
        before_bundle = run_board_analysis(
            board_or_path,
            discretization=discretization,
            stackup_preset=stackup_preset,
            net=net,
            intent=intent,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            device_powers_w=device_powers_w,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            top_n=top_n,
            max_grid_cells=max_grid_cells,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
        )
    else:
        before_bundle = baseline_bundle

    default_layer, _ = _default_via_span(before_bundle.board)
    via_only_items: list[Mapping[str, Any] | AdditivePatch | Via] = []
    legacy_lines: list[AdditivePatch] = []
    patches_to_apply: list[AdditivePatch] = []
    for idx, item in enumerate(candidate_vias):
        is_widen_patch = (
            isinstance(item, AdditivePatch) and item.kind in LINE_KINDS
        ) or (
            isinstance(item, Mapping)
            and str(item.get("kind") or "").strip().lower() in LINE_KINDS
        )
        if is_widen_patch:
            assert isinstance(item, (AdditivePatch, Mapping))
            line = _coerce_what_if_patch(
                item,
                default_net=before_bundle.target_net,
                default_layer=default_layer,
                index=idx,
            )
            if geometry_requests is not None:
                # Older clients sent LINEs through candidate_vias, sometimes in mils.
                # Keep these out of the unchecked via path and validate them like new requests.
                legacy_lines.append(line)
            else:
                patches_to_apply.append(line)
        else:
            via_only_items.append(item)

    if geometry_requests is None and candidate_patches:
        # Preserve the internal AdditivePatch and legacy endpoint-based interfaces.
        semantic = [
            p for p in candidate_patches if isinstance(p, Mapping) and (
                "trace_index" in p or p.get("kind") == PatchKind.FIT_MLCC
                or ("params" not in p and "start_mm" not in p and "start_mil" not in p)
            )
        ]
        if semantic:
            geometry_requests = semantic
            candidate_patches = [p for p in candidate_patches if p not in semantic]
    if candidate_patches:
        offset = len(patches_to_apply)
        for idx, patch_item in enumerate(candidate_patches):
            patches_to_apply.append(
                _coerce_what_if_patch(
                    patch_item,
                    default_net=before_bundle.target_net,
                    default_layer=default_layer,
                    index=offset + idx,
                )
            )

    work_board = before_bundle.board
    injected: list[Via] = []
    patch_summary: VirtualPatchSummary | None = None
    widened_traces_count = 0
    applied_patches_count = 0

    if via_only_items or (not patches_to_apply and not geometry_requests):
        work_board, injected = inject_virtual_vias(
            work_board,
            via_only_items,
            default_net=before_bundle.target_net,
        )
        applied_patches_count += len(injected)

    preview = None
    ground = gnd_net or (
        before_bundle.layout_intent and before_bundle.layout_intent.primary_ground_net()
    ) or "GND"
    temp_c = ambient_temp_c if ambient_temp_c is not None else (
        before_bundle.layout_intent.ambient_temp_c if before_bundle.layout_intent else 25.0
    )
    if geometry_requests is None and (
        include_pdn_preview or any(p.kind == PatchKind.FIT_MLCC for p in patches_to_apply)
    ):
        geometry_requests = []
    if geometry_requests is not None:
        from eprjphys.patching.semantic_candidates import (
            compile_semantic_candidates,
            describe_patch,
        )

        requested = len(candidate_vias) + len(candidate_patches or []) + len(geometry_requests)
        patches_to_apply, rejected = compile_semantic_candidates(
            work_board, [*legacy_lines, *geometry_requests],
            default_net=before_bundle.target_net, default_gnd_net=ground,
            voltage_v=before_bundle.voltage_v, temp_c=temp_c, existing=patches_to_apply,
            intent=before_bundle.layout_intent, catalog=catalog,
        )
        preview = {
            "requested": requested,
            "patches": [describe_patch(work_board, p) for p in patches_to_apply],
            "rejected": rejected,
            "legacy_vias_unchecked": len(via_only_items),
            "native_drc": "skipped",
            "native_readback": "skipped",
            "physical_verification": "unverified",
        }
    if patches_to_apply:
        vias_before_n = len(work_board.vias)
        work_board, patch_summary = apply_patches_to_geometry(work_board, patches_to_apply)
        if len(work_board.vias) > vias_before_n:
            injected.extend(work_board.vias[vias_before_n:])
        widened_traces_count = int(patch_summary.widened_traces)
        applied_patches_count += len(patch_summary.applied_patch_ids)

    applied = [
        p for p in patches_to_apply
        if patch_summary and p.patch_id in patch_summary.applied_patch_ids
    ]
    after_intent = before_bundle.layout_intent or intent
    has_mlcc = any(p.kind == PatchKind.FIT_MLCC for p in applied)
    if has_mlcc:
        from eprjphys.patching.joint_synthesis import updated_bom_intent

        after_intent = updated_bom_intent(after_intent, applied)
    after_bundle = run_board_analysis(
        work_board,
        dc_grid_origin_mm=_comparison_origin(before_bundle, coupled),
        stackup_preset=stackup_preset,
        net=before_bundle.target_net,
        intent=after_intent,
        intent_path=intent_path,
        source_refs=before_bundle.source_refs,
        sink_refs=before_bundle.sink_refs,
        voltage_v=before_bundle.voltage_v,
        current_a=before_bundle.current_a,
        sink_currents=before_bundle.sink_currents,
        sink_weights=before_bundle.sink_weights,
        device_powers_w=before_bundle.device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        top_n=top_n,
        max_grid_cells=max_grid_cells,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
    )

    before_m = _bundle_metrics_dict(before_bundle)
    after_m = _bundle_metrics_dict(after_bundle)
    delta_m = _compute_delta_metrics(before_m, after_m)
    conditions = _trial_conditions(before_bundle, dx_mm) if preview is not None else None
    pdn_preview = None
    if has_mlcc or include_pdn_preview:
        from eprjphys.patching.semantic_candidates import compare_pdn

        pdn_preview, reviews = compare_pdn(
            before_bundle, after_bundle, ground=ground, temp_c=temp_c,
            options=dict(pdn or {}), applied=applied,
        )
        assert conditions is not None
        conditions["evidence_summary"]["review_items"] = reviews
        if has_mlcc:
            conditions["review_reasons"].append("confirm_bom_and_model")
    return WhatIfResult(
        before_bundle=before_bundle,
        after_bundle=after_bundle,
        injected_vias=injected,
        before_metrics=before_m,
        after_metrics=after_m,
        delta_metrics=delta_m,
        applied_patches_count=applied_patches_count,
        widened_traces_count=widened_traces_count,
        patch_summary=patch_summary,
        preview=preview,
        conditions=conditions,
        pdn_preview=pdn_preview,
    )


# ---------------------------------------------------------------------------
# 5. Post-patch re-check, BeforeAfterComparison, and HTML comparison report
# ---------------------------------------------------------------------------


def _coerce_patch_status_entries(
    raw_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] | None,
) -> list[PatchStatusEntry]:
    if not raw_entries:
        return []
    out: list[PatchStatusEntry] = []
    for item in raw_entries:
        if isinstance(item, PatchStatusEntry):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(
                PatchStatusEntry(
                    patch_id=str(item.get("patch_id") or "patch"),
                    kind=str(item.get("kind") or "add_current_via"),
                    net=str(item.get("net") or ""),
                    layer=str(item.get("layer") or "TopLayer"),
                    status=str(item.get("status") or "applied"),
                    new_drc_errors=int(item.get("new_drc_errors", 0) or 0),
                    summary=str(item.get("summary") or item.get("description") or ""),
                )
            )
    return out


def build_before_after_comparison(
    before: BoardAnalysisBundle | Mapping[str, Any],
    after_bundle: BoardAnalysisBundle,
    *,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
    comparison_mode: str = "post_patch",
) -> BeforeAfterComparison:
    """Build `BeforeAfterComparison`, populating optional Phase 2 fields when supported."""
    b_m = _bundle_metrics_dict(before) if isinstance(before, BoardAnalysisBundle) else dict(before)
    a_m = _bundle_metrics_dict(after_bundle)

    entries = _coerce_patch_status_entries(patch_entries)
    kwargs: dict[str, Any] = {
        "before_max_ir_drop_mv": float(b_m.get("max_drop_mv", 0.0) or 0.0),
        "after_max_ir_drop_mv": float(a_m.get("max_drop_mv", 0.0) or 0.0),
        "before_peak_temp_c": b_m.get("peak_temp_c"),
        "after_peak_temp_c": a_m.get("peak_temp_c"),
        "before_peak_j_a_per_mm2": b_m.get("peak_j_a_per_mm2"),
        "after_peak_j_a_per_mm2": a_m.get("peak_j_a_per_mm2"),
        "before_return_crossings": int(b_m.get("split_crossings_count", 0) or 0),
        "after_return_crossings": int(a_m.get("split_crossings_count", 0) or 0),
        "patch_entries": entries,
        "downgrade_advice": list(downgrade_advice),
    }

    # Feature-detect optional Phase 2 fields added by @ux-panel on BeforeAfterComparison.
    comp_fields = {f.name for f in dataclasses.fields(BeforeAfterComparison)}
    optional_values: dict[str, Any] = {
        "net": after_bundle.target_net,
        "comparison_mode": comparison_mode,
        "before_overloaded_vias": int(b_m.get("overloaded_vias_count", 0) or 0),
        "after_overloaded_vias": int(a_m.get("overloaded_vias_count", 0) or 0),
        "before_loop_drop_mv": b_m.get("loop_drop_mv"),
        "after_loop_drop_mv": a_m.get("loop_drop_mv"),
    }
    for k, v in optional_values.items():
        if k in comp_fields:
            kwargs[k] = v

    return BeforeAfterComparison(**kwargs)


def comparison_to_dict(
    comparison: BeforeAfterComparison,
    *,
    before_metrics: Mapping[str, Any] | None = None,
    after_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize `BeforeAfterComparison` to canonical JSON dict for HTTP/MCP responses."""
    b_ov = getattr(comparison, "before_overloaded_vias", None)
    if b_ov is None and before_metrics is not None:
        b_ov = int(before_metrics.get("overloaded_vias_count", 0) or 0)
    a_ov = getattr(comparison, "after_overloaded_vias", None)
    if a_ov is None and after_metrics is not None:
        a_ov = int(after_metrics.get("overloaded_vias_count", 0) or 0)

    b_loop = getattr(comparison, "before_loop_drop_mv", None)
    if b_loop is None and before_metrics is not None:
        b_loop = before_metrics.get("loop_drop_mv")
    a_loop = getattr(comparison, "after_loop_drop_mv", None)
    if a_loop is None and after_metrics is not None:
        a_loop = after_metrics.get("loop_drop_mv")

    out: dict[str, Any] = {
        "before_max_ir_drop_mv": _q0(comparison.before_max_ir_drop_mv, PREC_MV),
        "after_max_ir_drop_mv": _q0(comparison.after_max_ir_drop_mv, PREC_MV),
        "before_peak_temp_c": (
            quantize_float(comparison.before_peak_temp_c, PREC_TEMP_C)
            if comparison.before_peak_temp_c is not None
            else None
        ),
        "after_peak_temp_c": (
            quantize_float(comparison.after_peak_temp_c, PREC_TEMP_C)
            if comparison.after_peak_temp_c is not None
            else None
        ),
        "before_peak_j_a_per_mm2": (
            quantize_float(comparison.before_peak_j_a_per_mm2, PREC_J)
            if comparison.before_peak_j_a_per_mm2 is not None
            else None
        ),
        "after_peak_j_a_per_mm2": (
            quantize_float(comparison.after_peak_j_a_per_mm2, PREC_J)
            if comparison.after_peak_j_a_per_mm2 is not None
            else None
        ),
        "before_overloaded_vias": b_ov,
        "after_overloaded_vias": a_ov,
        "before_return_crossings": int(comparison.before_return_crossings),
        "after_return_crossings": int(comparison.after_return_crossings),
        "patch_entries": [
            {
                "patch_id": p.patch_id,
                "kind": p.kind,
                "net": p.net,
                "layer": p.layer,
                "status": p.status,
                "new_drc_errors": int(p.new_drc_errors),
                "summary": p.summary,
            }
            for p in comparison.patch_entries
        ],
    }
    if b_loop is not None or a_loop is not None:
        out["before_loop_drop_mv"] = (
            quantize_float(float(b_loop), PREC_MV) if b_loop is not None else None
        )
        out["after_loop_drop_mv"] = (
            quantize_float(float(a_loop), PREC_MV) if a_loop is not None else None
        )
    return out


@dataclass(slots=True)
class RecheckResult:
    after_bundle: BoardAnalysisBundle
    before_metrics: dict[str, Any]
    after_metrics: dict[str, Any]
    delta_metrics: dict[str, Any]
    comparison: BeforeAfterComparison
    revision: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.revision,
            **compare_metrics(self.before_metrics, self.after_metrics),
            "board_name": self.after_bundle.board.name,
            "net": self.after_bundle.target_net,
            "before": dict(self.before_metrics),
            "after": dict(self.after_metrics),
            "delta": dict(self.delta_metrics),
            "comparison": comparison_to_dict(
                self.comparison,
                before_metrics=self.before_metrics,
                after_metrics=self.after_metrics,
            ),
        }


def run_recheck(
    before_bundle_or_summary: BoardAnalysisBundle | Mapping[str, Any],
    updated_board_or_path: BoardGeometry | Path | str,
    *,
    after_bundle: BoardAnalysisBundle | None = None,
    expected_prediction: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
) -> RecheckResult:
    """Re-read an updated board (bypassing stale cache), re-solve, and assemble Before/After."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None and max_grid_cells == 500_000:
        max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
    if isinstance(before_bundle_or_summary, BoardAnalysisBundle):
        before_m = _bundle_metrics_dict(before_bundle_or_summary)
        net = net or before_bundle_or_summary.target_net
        source_refs = source_refs or before_bundle_or_summary.source_refs
        sink_refs = sink_refs or before_bundle_or_summary.sink_refs
        voltage_v = voltage_v if voltage_v is not None else before_bundle_or_summary.voltage_v
        current_a = current_a if current_a is not None else before_bundle_or_summary.current_a
        sink_currents = (
            sink_currents if sink_currents is not None else before_bundle_or_summary.sink_currents
        )
        sink_weights = (
            sink_weights if sink_weights is not None else before_bundle_or_summary.sink_weights
        )
        device_powers_w = (
            device_powers_w
            if device_powers_w is not None
            else before_bundle_or_summary.device_powers_w
        )
    else:
        raw_b = dict(before_bundle_or_summary)
        before_m = {
            "max_drop_mv": float(raw_b.get("max_drop_mv", raw_b.get("max_ir_drop_mv", 0.0)) or 0.0),
            "min_voltage_v": raw_b.get("min_voltage_v"),
            "peak_j_a_per_mm2": raw_b.get(
                "peak_j_a_per_mm2", raw_b.get("peak_current_density_a_per_mm2")
            ),
            "peak_temp_c": raw_b.get("peak_temp_c"),
            "peak_temp_rise_c": raw_b.get("peak_temp_rise_c"),
            "overloaded_vias_count": int(
                raw_b.get("overloaded_vias_count", raw_b.get("via_overloaded_count", 0)) or 0
            ),
            "warning_vias_count": int(raw_b.get("warning_vias_count", 0) or 0),
            "split_crossings_count": int(
                raw_b.get("split_crossings_count", raw_b.get("return_path_crossings", 0)) or 0
            ),
        }
        if raw_b.get("loop_drop_mv") is not None:
            before_m["loop_drop_mv"] = float(raw_b["loop_drop_mv"])

    if after_bundle is None:
        after_bundle = run_board_analysis(
            updated_board_or_path,
            dc_grid_origin_mm=_comparison_origin(before_bundle_or_summary, coupled),
            stackup_preset=stackup_preset,
            net=net,
            intent=intent,
            intent_path=intent_path,
            source_refs=source_refs,
            sink_refs=sink_refs,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            device_powers_w=device_powers_w,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=skip_return_path,
            top_n=top_n,
            max_grid_cells=max_grid_cells,
            include_loop_gnd=include_loop_gnd,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
            force_refresh=True,
        )
    after_m = _bundle_metrics_dict(after_bundle)
    delta_m = _compute_delta_metrics(before_m, after_m)
    comparison = build_before_after_comparison(
        before_m,
        after_bundle,
        patch_entries=patch_entries,
        downgrade_advice=downgrade_advice,
        comparison_mode="post_patch",
    )
    revision = (
        _revision_comparison(
            before_bundle_or_summary.source_board or before_bundle_or_summary.board,
            after_bundle.source_board or after_bundle.board,
        )
        if isinstance(before_bundle_or_summary, BoardAnalysisBundle)
        else dict(
            evaluation_kind="actual_board_recheck", board_modified_on_disk=False,
            board_changed=None, geometry_changed=None, bom_changed=None,
            before_board_fingerprint=before_bundle_or_summary.get("board_fingerprint"),
            after_board_fingerprint=compute_board_revision_fingerprint(
                after_bundle.source_board or after_bundle.board
            ),
            recheck_notice="unknown_before_snapshot",
        )
    )
    conditions = _trial_conditions(
        before_bundle_or_summary if isinstance(before_bundle_or_summary, BoardAnalysisBundle)
        else after_bundle, dx_mm, kind="actual_board_recheck",
    )
    revision.update(conditions)
    if expected_prediction is not None:
        revision["prediction_vs_actual"] = prediction_vs_actual(
            expected_prediction, revision, net=after_bundle.target_net,
            actual_mv=delta_m["max_drop_mv"], baseline_mv=before_m["max_drop_mv"],
            conditions=conditions["trial_conditions"],
            after_conditions=_trial_values(after_bundle),
        )
    return RecheckResult(
        after_bundle=after_bundle,
        before_metrics=before_m,
        after_metrics=after_m,
        delta_metrics=delta_m,
        comparison=comparison,
        revision=revision,
    )


def render_comparison_html(
    before: BoardAnalysisBundle | Mapping[str, Any],
    after_bundle: BoardAnalysisBundle,
    *,
    patch_result: PatchGenerationResult | None = None,
    patch_entries: Sequence[PatchStatusEntry | Mapping[str, Any]] = (),
    downgrade_advice: Sequence[DowngradedRecommendation] = (),
    ambient_temp_c: float = 25.0,
    comparison_mode: str = "post_patch",
    out_path: Path | None = None,
) -> str:
    """Render a standalone offline HTML Before/After comparison report."""
    downgrades = list(downgrade_advice)
    if not downgrades and patch_result is not None:
        downgrades = list(patch_result.downgrade_advice)

    entries = _coerce_patch_status_entries(patch_entries)
    if not entries and patch_result is not None:
        entries = [
            PatchStatusEntry(
                patch_id=p.patch_id,
                kind=p.kind.value,
                net=p.net,
                layer=p.layer,
                status="applied",
                new_drc_errors=0,
                summary=p.rationale,
            )
            for p in patch_result.patches
        ]

    comparison = build_before_after_comparison(
        before,
        after_bundle,
        patch_entries=entries,
        downgrade_advice=downgrades,
        comparison_mode=comparison_mode,
    )
    report_data = build_html_report_data(
        after_bundle,
        patch_result=patch_result,
        comparison=comparison,
        ambient_temp_c=ambient_temp_c,
    )
    return render_interactive_html_report(report_data, out_path=out_path)


# ---------------------------------------------------------------------------
# 6. Full-board multi-rail health scan
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RailScanItem:
    rank: int
    net: str
    health_level: str  # "error" | "warn" | "ok"
    severity_score: float
    nominal_voltage_v: float
    current_a: float
    max_drop_mv: float
    max_drop_limit_mv: float
    ir_drop_ratio: float
    voltage_drop_pct: float
    peak_temp_c: float | None
    peak_temp_rise_c: float | None
    via_max_utilization: float
    overloaded_vias_count: int
    source_refs: list[str]
    sink_refs: list[str]
    loop_drop_mv: float | None = None
    error: str | None = None
    precheck: dict[str, Any] = field(default_factory=dict)
    safe_current_envelope: dict[str, Any] = field(default_factory=dict)
    trial_conditions: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    input_sources: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rank": self.rank,
            "net": self.net,
            "health_level": self.health_level,
            "severity_score": _q0(self.severity_score, 3),
            "nominal_voltage_v": _q0(self.nominal_voltage_v, PREC_V),
            "current_a": _q0(self.current_a, PREC_A),
            "max_drop_mv": _q0(self.max_drop_mv, PREC_MV),
            "max_drop_limit_mv": _q0(self.max_drop_limit_mv, PREC_MV),
            "precheck": self.precheck,
            "safe_current_envelope": self.safe_current_envelope,
            "health_basis": (
                "unit_current_trial" if self.precheck.get("mode") == "normalized" else "operating"
            ),
            "ir_drop_ratio": _q0(self.ir_drop_ratio, PREC_RATIO),
            "voltage_drop_pct": _q0(self.voltage_drop_pct, PREC_PCT),
            "peak_temp_c": (
                quantize_float(self.peak_temp_c, PREC_TEMP_C)
                if self.peak_temp_c is not None
                else None
            ),
            "peak_temp_rise_c": (
                quantize_float(self.peak_temp_rise_c, PREC_TEMP_C)
                if self.peak_temp_rise_c is not None
                else None
            ),
            "via_max_utilization": _q0(self.via_max_utilization, PREC_RATIO),
            "overloaded_vias_count": int(self.overloaded_vias_count),
            "source_refs": list(self.source_refs),
            "sink_refs": list(self.sink_refs),
        }
        if self.loop_drop_mv is not None:
            out["loop_drop_mv"] = _q0(self.loop_drop_mv, PREC_MV)
        if self.error:
            out["error"] = self.error
        return out


@dataclass(slots=True)
class RailScanReport:
    board_name: str
    rails: list[RailScanItem] = field(default_factory=list)
    skipped_rails: list[str] = field(default_factory=list)
    skipped_envelopes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def safe_current_envelope(self) -> dict[str, Any]:
        reports = [r.safe_current_envelope for r in self.rails] + self.skipped_envelopes
        branches = [b for e in reports for b in e.get("branches", ())]
        rated = sum(b.get("i_max_a") is not None for b in branches)
        summary = f"识别到 {len(reports)} 条电源轨，{len(branches)} 条支路中 {rated} 条可估算电流。"
        if any(r.precheck.get("mode") == "normalized" for r in self.rails):
            summary += "未知电流时，1 A 只是单位激励，原有健康分级不代表实际合格或超限。"
        return {
            "version": 1,
            "signoff": False,
            "branch_count": len(branches),
            "rated_count": rated,
            "summary_zh": summary,
            "question": most_valuable_question(reports),
            "skipped_rails": [
                {k: v for k, v in r.items() if k != "question"} for r in self.skipped_envelopes
            ],
        }

    def to_dict(self, *, surface: str | None = None) -> dict[str, Any]:
        rows = [r.to_dict() for r in self.rails]
        # Exactly one decision question for the board, not one per rail.
        for row in rows:
            row["safe_current_envelope"] = {
                k: v for k, v in row["safe_current_envelope"].items() if k != "question"
            }
        result = {
            "board_name": self.board_name,
            "scanned_count": len(self.rails),
            "skipped_rails": list(self.skipped_rails),
            "rails": rows,
            "safe_current_envelope": self.safe_current_envelope,
        }
        return _seal_pipeline_dict(result, surface) if surface else result


def scan_all_rails(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    dc_grid_origins_mm: Mapping[str, tuple[float, float]] | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = 25.0,
    max_grid_cells: int = 200_000,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    on_rail_done: Callable[[dict[str, Any]], None] | None = None,
) -> RailScanReport:
    """Scan analyzable rails, reporting each completion before the final severity sort.

    on_rail_done receives a detached item dictionary (rank 0 until ranking) or
    a skipped envelope for each attempted rail. Pre-excluded nets are listed
    separately in rails_init; they never enter the executor.
    """
    tracker = current_progressive_tracker()
    check_solver_cancelled()
    if tracker is not None:
        tracker.start_stage("rails_init")
    _perf_budget = current_performance_budget()
    if _perf_budget is not None:
        if max_grid_cells == 200_000:
            max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
        if max_rails == 20 and _perf_budget.max_rails is None:
            max_rails = None
    board = _ensure_board(board_or_path)
    if intent is None:
        intent, _ = load_or_draft_intent(
            board,
            board_path=None if isinstance(board_or_path, BoardGeometry) else board_or_path,
            intent_path=intent_path,
        )

    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    copper_nets.update(v.net for v in board.vias if v.net)
    candidate_nets: list[str] = []
    seen: set[str] = set()

    for rail in sorted(intent.rails, key=lambda item: item.net):
        if rail.net in copper_nets and rail.net not in seen:
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(rail.net)
                seen.add(rail.net)

    # Fallback if no power-named nets were analyzable: include non-ground copper nets with >=2 refs.
    if not candidate_nets:
        for net_name in sorted(copper_nets):
            if net_name in seen or is_ground_net_name(net_name):
                continue
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(net_name)
                seen.add(net_name)

    options = screening_options(
        {
            "max_ir_drop_mv": max_ir_drop_mv,
            "drop_pct": drop_pct,
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        }
    )
    items: list[RailScanItem] = []
    skipped: list[str] = []
    skipped_envelopes = []

    scan_count = len(candidate_nets) if max_rails is None else max(1, int(max_rails))
    for rail in intent.rails:
        if rail.net not in seen:
            skipped_envelopes.append(
                {
                    "net": rail.net,
                    "status": "unrated",
                    "reason": "missing_copper"
                    if rail.net not in copper_nets
                    else "missing_terminals",
                }
            )
    for net_name in candidate_nets[scan_count:]:
        skipped_envelopes.append({"net": net_name, "status": "omitted", "reason": "max_rails"})

    def _scan_one_rail(net_name: str) -> tuple[str, Any]:
        check_solver_cancelled()
        matching = next((r for r in intent.rails if r.net == net_name), None)
        limit_mv = (
            float(matching.max_ir_drop_mv)
            if (matching is not None and matching.max_ir_drop_mv > 0.0)
            else DEFAULT_MAX_IR_DROP_MV
        )
        try:
            bundle = run_board_analysis(
                board,
                discretization=discretization,
                dc_grid_origin_mm=(dc_grid_origins_mm or {}).get(net_name),
                net=net_name,
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=5,
                max_grid_cells=max_grid_cells,
                include_loop_gnd=include_loop_gnd,
                **options,
            )
        except Exception as exc:
            if isinstance(exc, SolverWorkerError) and exc.error_code == "CANCELLED":
                raise
            check_solver_cancelled()
            # A disconnected legacy aggregate must not hide a valid independent
            # connector. Preserve every unrated terminal and the legacy skipped list.
            if matching and matching.source_refs:
                fallback = resolve_precheck(
                    matching,
                    voltage_v=matching.nominal_voltage_v or 3.3,
                    current_a=None,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    temp_c=ambient_temp_c if ambient_temp_c is not None else intent.ambient_temp_c,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    budget_mv=max_ir_drop_mv,
                    warn_pct=drop_pct,
                )
                physical = (
                    apply_stackup_preset(board, intent.stackup_preset)
                    if intent.stackup_preset
                    else board
                )
                req = envelope_spec(
                    physical,
                    matching,
                    fallback,
                    net=net_name,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    nominal_currents=nominal_loads(intent.analysis, net_name),
                    policy=EnvelopePolicy.from_options(
                        intent.analysis.get("safe_current_envelope") or {}, options
                    ),
                    dx_mm=dx_mm,
                    max_grid_cells=max_grid_cells,
                    include_loop_gnd=include_loop_gnd,
                )
                return ("skip", (net_name, solve_safe_current_envelope(physical, req)))
            return (
                "skip",
                (net_name, {"net": net_name, "status": "unrated", "reason": "missing_roles"}),
            )

        limit_mv = float(bundle.precheck.get("budget_mv", limit_mv))
        max_drop_mv = float(bundle.ir_result.max_ir_drop_v) * 1.0e3
        ir_ratio = max_drop_mv / max(limit_mv, 1e-6)
        v_drop_pct = (max_drop_mv / max(abs(bundle.voltage_v) * 1e3, 1e-6)) * 100.0
        peak_t = (
            float(bundle.coupled_result.peak_temp_c) if bundle.coupled_result is not None else None
        )
        peak_tr = (
            float(bundle.coupled_result.peak_temp_rise_c)
            if bundle.coupled_result is not None
            else None
        )
        via_util = float(bundle.via_report.max_utilization)
        ov_count = int(bundle.via_report.overloaded_count)
        loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)

        # Severity scoring: IR-drop violation ratio + temp rise + via overload/utilization.
        temp_term = max(0.0, (peak_tr or 0.0) / 30.0)
        via_term = via_util + 0.5 * ov_count
        severity = ir_ratio * 2.0 + temp_term * 1.5 + via_term

        if ir_ratio >= 1.0 or ov_count > 0 or (peak_tr is not None and peak_tr >= 40.0):
            health = "error"
        elif ir_ratio >= 0.6 or via_util >= 0.8 or (peak_tr is not None and peak_tr >= 20.0):
            health = "warn"
        else:
            health = "ok"

        return (
            "ok",
            RailScanItem(
                rank=0,
                net=net_name,
                health_level=envelope_health(health, bundle.safe_current_envelope),
                severity_score=severity,
                nominal_voltage_v=bundle.voltage_v,
                current_a=bundle.current_a,
                max_drop_mv=max_drop_mv,
                max_drop_limit_mv=limit_mv,
                ir_drop_ratio=ir_ratio,
                voltage_drop_pct=v_drop_pct,
                peak_temp_c=peak_t,
                peak_temp_rise_c=peak_tr,
                via_max_utilization=via_util,
                overloaded_vias_count=ov_count,
                source_refs=sorted(bundle.source_refs),
                sink_refs=sorted(bundle.sink_refs),
                loop_drop_mv=loop_mv,
                precheck=bundle.precheck,
                safe_current_envelope=bundle.safe_current_envelope,
                trial_conditions=_trial_values(bundle),
                input_sources=bundle.input_sources,
            ),
        )

    target_nets = candidate_nets[:scan_count]
    total = len(target_nets)
    if tracker is not None:
        tracker.emit_delta(
            "rails_init",
            {"board_name": board.name, "nets": target_nets, "total_rails": total,
             "skipped_envelopes": skipped_envelopes},
            stage_id="rails_init", mark_stage_done=True,
        )
        tracker.start_stage("rail_scan")

    # Publish from the request thread as soon as a job finishes. Keep input
    # order for the legacy skipped lists as well as the eventual severity sort.
    rail_results: dict[str, tuple[str, Any]] = {}

    def _publish(net_name, result):
        check_solver_cancelled()
        rail_results[net_name] = result
        if on_rail_done is None and tracker is None:
            return
        done = len(rail_results)
        kind, payload = result
        row = payload.to_dict() if kind == "ok" else payload[1]
        if tracker is not None:
            tracker.update_subprogress(
                "rail_scan", done / total, f"已完成 {done}/{total} 路电源", done, total
            )
            key, field_name = (
                ("rail_item", "rail") if kind == "ok" else ("rail_skipped", "skipped_envelope")
            )
            tracker.emit_delta(key, {field_name: row, "done_rails": done, "total_rails": total})
        if on_rail_done is not None:
            on_rail_done(deepcopy(row))
        check_solver_cancelled()

    if _perf_budget is not None and total > 1 and _perf_budget.cpu_threads > 1:
        with ThreadPoolExecutor(max_workers=min(total, _perf_budget.cpu_threads)) as pool:
            futures = {
                pool.submit(contextvars.copy_context().run, _scan_one_rail, net): net
                for net in target_nets
            }
            for future in as_completed(futures):
                _publish(futures[future], future.result())
    else:
        for net_name in target_nets:
            _publish(net_name, _scan_one_rail(net_name))

    for target in target_nets:
        kind, payload = rail_results[target]
        if kind == "ok":
            items.append(payload)
        else:
            net_name, env_entry = payload
            skipped.append(net_name)
            skipped_envelopes.append(env_entry)

    health_rank = {"error": 0, "warn": 1, "ok": 2}
    items.sort(
        key=lambda r: (
            health_rank.get(r.health_level, 2),
            -round(r.severity_score, 4),
            -round(r.max_drop_mv, 4),
            r.net,
        )
    )
    for idx, item in enumerate(items, start=1):
        item.rank = idx

    if tracker is not None:
        tracker.finish_stage("rail_scan")
    if tracker is not None or on_rail_done is not None:
        record_progress_hook("rail_scan", total)
    return RailScanReport(
        board_name=board.name,
        rails=items,
        skipped_rails=skipped,
        skipped_envelopes=skipped_envelopes,
    )


# ---------------------------------------------------------------------------
# 7. Patch generation, transactional apply, and compact serializers
# ---------------------------------------------------------------------------


def generate_patches_for_bundle(
    bundle: BoardAnalysisBundle, *, constraints: PatchConstraints | None = None
) -> PatchGenerationResult:
    _perf_b = current_performance_budget()
    max_per_kind = int(getattr(constraints, "max_patches_per_kind", 5) or 5)
    candidate_cap = (
        max(5, max_per_kind)
        if (_perf_b is not None and len(bundle.board.copper_layers()) >= 6)
        else max(12, max_per_kind * 2)
    )
    ir_hs = [
        IrDropHotspot(
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in bundle.ir_result.hotspots[:candidate_cap]
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=bundle.target_net,
            )
            for h in bundle.coupled_result.thermal_result.hotspots
            if float(h.temp_rise_c) >= 5.0
        ][:candidate_cap]
        if bundle.coupled_result is not None
        else []
    )
    via_pad_lookup = {
        (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in bundle.ir_result.via_currents
    }
    ov_vias = [
        OverloadedViaSpec(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
            pad_mm=max(
                via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0),
                v.drill_mm + 0.25,
            ),
        )
        for v in bundle.via_report.top_overloaded
        if v.status in {"WARNING", "OVERLOAD"}
    ][:candidate_cap]
    rp_crossings = (
        bundle.return_path_report.crossings if bundle.return_path_report is not None else ()
    )
    patch_kwargs: dict[str, Any] = {
        "ir_hotspots": ir_hs,
        "thermal_hotspots": th_hs,
        "overloaded_vias": ov_vias,
        "return_path_crossings": rp_crossings,
        "constraints": constraints,
    }
    if "via_audit" in inspect.signature(generate_additive_patches).parameters:
        patch_kwargs["via_audit"] = getattr(bundle.return_path_report, "via_audit", None)
    return generate_additive_patches(
        bundle.board,
        **patch_kwargs,
    )


def apply_patches_transactionally(
    board_path: Path,
    patches: Sequence[AdditivePatch],
    *,
    apply: bool = False,
    top_n: int = 10,
    adapter: BoardAdapter | LcedaCliAdapter | None = None,
    client: LcedaCliClient | None = None,
    patch_writer: Any | None = None,
    target_id: str | None = None,
) -> dict[str, Any]:
    """Execute additive patches through `LcedaCliAdapter` / `PatchGate` with verified rollback."""
    if any(widening_disabled(p.kind) for p in patches):
        raise ValueError("Unsupported patch kind")
    if not apply:
        return {
            "dry_run": True,
            "applied": False,
            "apply_status": "dry_run_only",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
        }

    if not patches:
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "no_patches",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "apply_note": "No candidate patches generated for this rail.",
        }

    # Case 1: Caller injected an explicit BoardAdapter (e.g. LcedaCliAdapter or test adapter).
    if adapter is not None:
        outcomes_dicts: list[dict[str, Any]] = []
        applied_n = 0
        rolled_n = 0
        failed_n = 0

        if isinstance(adapter, LcedaCliAdapter):
            try:
                for patch in patches:
                    tx_res: TransactionalPatchResult = adapter.apply_patch_transactionally(
                        patch,
                        dry_run=False,
                        patch_writer=patch_writer,
                    )
                    outcomes_dicts.append(tx_res.to_compact_dict(top_n=top_n))
                    if tx_res.status == "applied":
                        applied_n += 1
                    elif tx_res.status == "rolled_back":
                        rolled_n += 1
                    else:
                        failed_n += 1
                        if is_line_plan(patch):
                            # Missing receipts or failed restoration are not safe to retry.
                            failed_n += len(patches) - len(outcomes_dicts)
                            break
            finally:
                with contextlib.suppress(Exception):
                    adapter.close()
        else:
            gate = PatchGate(adapter, target_id=target_id or board_path.name)
            for patch in patches:
                g_out: GateOutcome = gate.execute(
                    patch,
                    dry_run=False,
                    drc_scope="full",
                    geometric_passed=True,
                )
                entry = g_out.to_compact_dict(top_n=top_n)
                entry["evidence"] = g_out.evidence.to_dict()
                outcomes_dicts.append(entry)
                if g_out.status == "applied":
                    applied_n += 1
                elif g_out.status == "rolled_back":
                    rolled_n += 1
                else:
                    failed_n += 1
                    if g_out.status == "uncertain":
                        failed_n += len(patches) - len(outcomes_dicts)
                        break

        if applied_n > 0:
            invalidate_board_cache(board_path)
        if applied_n == len(patches):
            status = "applied"
        elif applied_n > 0:
            status = "partial_applied"
        elif rolled_n > 0 and failed_n == 0:
            status = "rolled_back"
        else:
            status = "apply_failed"

        return {
            "dry_run": False,
            "applied": applied_n > 0,
            "apply_status": status,
            "applied_count": applied_n,
            "rolled_back_count": rolled_n,
            "failed_count": failed_n,
            "patch_results": outcomes_dicts[:top_n],
        }

    # Case 2: Standard real CLI transactional apply path via lceda-pro.
    epcb2 = resolve_epcb2_file(board_path)
    if epcb2 is None:
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "blocked_non_epcb2_input",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "apply_note": "requires_epcb2_input",
        }

    if client is None:
        cli_status = inspect_lceda_cli()
        if not cli_status.available or not cli_status.meets_minimum:
            return {
                "dry_run": False,
                "applied": False,
                "apply_status": "blocked_cli_unavailable",
                "applied_count": 0,
                "rolled_back_count": 0,
                "failed_count": 0,
                "apply_note": cli_status.note,
            }
        client = LcedaCliClient()

    lceda_adapter = LcedaCliAdapter(
        client=client,
        project_path=board_path,
        epcb2_path=epcb2,
        headless=True,
        auto_repour=True,
    )
    return apply_patches_transactionally(
        board_path,
        patches,
        apply=True,
        top_n=top_n,
        adapter=lceda_adapter,
        patch_writer=patch_writer,
        target_id=target_id,
    )


def bundle_to_compact_dict(
    bundle: BoardAnalysisBundle,
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    ir = bundle.ir_result
    dx_q = quantize_float(ir.dx_mm, PREC_MM)
    dy_q = quantize_float(ir.dy_mm, PREC_MM)

    kept_hotspots, hotspots_omitted = truncate_top_n(
        ir.hotspots,
        top_n,
        sort_key=hotspot_sort_key,
    )
    hotspot_items = [
        {
            "layer": h.layer,
            "x_mm": quantize_float(h.x_mm, PREC_MM),
            "y_mm": quantize_float(h.y_mm, PREC_MM),
            "current_density_a_per_mm2": quantize_float(h.current_density_a_per_mm2, PREC_J),
            "ir_drop_mv": quantize_float(h.ir_drop_mv, PREC_MV),
        }
        for h in kept_hotspots
    ]

    non_ok_vias = [v for v in bundle.via_report.top_overloaded if v.status != "OK"]
    kept_vias, vias_omitted = truncate_top_n(
        non_ok_vias,
        top_n,
        sort_key=via_sort_key,
    )
    via_items: list[dict[str, Any]] = []
    for v in kept_vias:
        v_item: dict[str, Any] = {
            "via_id": v.via_id,
            "x_mm": quantize_float(v.x_mm, PREC_MM),
            "y_mm": quantize_float(v.y_mm, PREC_MM),
            "current_a": quantize_float(v.abs_current_a, PREC_A),
            "utilization": quantize_float(v.utilization, PREC_RATIO),
            "status": v.status,
        }
        if v.field_loss_w is not None:
            v_item["solved_loss_mw"] = v.field_loss_w * 1e3
            v_item["field_connected"] = v.field_connected
        if v.recommended_additional_vias > 0:
            v_item["add_vias"] = int(v.recommended_additional_vias)
        via_items.append(v_item)

    via_block: dict[str, Any] = {
        "passed": bundle.via_report.passed,
        "total_vias": bundle.via_report.total_vias,
        "overloaded_count": bundle.via_report.overloaded_count,
        "warning_count": bundle.via_report.warning_count,
        "max_utilization": quantize_float(bundle.via_report.max_utilization, PREC_RATIO),
        "top_overloaded": via_items,
    }
    if vias_omitted > 0:
        via_block["top_overloaded_omitted"] = vias_omitted
    via_compact = compact_value(
        via_block,
        omit_defaults={
            "total_vias": 0,
            "overloaded_count": 0,
            "warning_count": 0,
            "max_utilization": 0.0,
        },
        keep_keys=frozenset({"passed"}),
    )

    data: dict[str, Any] = {
        "precheck": bundle.precheck,
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "source_refs": sorted(bundle.source_refs),
        "sink_refs": sorted(bundle.sink_refs),
        "voltage_v": quantize_float(bundle.voltage_v, PREC_V),
        "total_current_a": quantize_float(ir.total_current_a, PREC_A),
        "dx_mm": dx_q,
        "solver_used": ir.solver_used,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "sink_avg_ir_drop_mv": quantize_float(ir.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "joule_power_w": quantize_float(ir.joule_power_w, PREC_W),
        "peak_current_density_a_per_mm2": quantize_float(ir.peak_current_density_a_per_mm2, PREC_J),
        "active_cell_count": ir.active_cell_count,
        "island_count": ir.island_count,
        "island_cell_count": ir.island_cell_count,
        "skipped_sinks": sorted(ir.skipped_sinks),
        "top_hotspots": hotspot_items,
        "via_check": via_compact,
    }
    if getattr(ir, "contact_calibration", None) is not None:
        data["contact_calibration"] = ir.contact_calibration
    if ir.balance is not None:
        data["dc_checks"] = {
            "balance_passed": ir.balance.passed,
            "load_complete": not ir.skipped_sinks,
            "max_kcl_ua": ir.balance.max_node_imbalance_a * 1e6,
            "port_error_ua": ir.balance.port_imbalance_a * 1e6,
            "work_error_uw": ir.balance.work_error_w * 1e6,
            "power_map_error_uw": ir.balance.power_map_error_w * 1e6,
            "mesh_check": "local_roi" if getattr(bundle.roi_result, "rois", ()) else "unchecked",
        }
    if dy_q != dx_q:
        data["dy_mm"] = dy_q
    if hotspots_omitted > 0:
        data["top_hotspots_omitted"] = hotspots_omitted

    et_unconverged = bundle.coupled_result is not None and not bundle.coupled_result.converged
    res_val = float(ir.residual_norm)
    if et_unconverged or not math.isfinite(res_val) or abs(res_val) >= 1e-6:
        data["residual_norm"] = quantize_float(res_val, 6)

    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        kept_th, th_omitted = truncate_top_n(
            cr.thermal_result.hotspots,
            top_n,
            sort_key=thermal_hotspot_sort_key,
        )
        et_block: dict[str, Any] = {
            "converged": cr.converged,
            "boundary_converged": cr.thermal_result.boundary_converged,
            "heat_balance_error_uw": cr.thermal_result.heat_balance_error_w * 1e6,
            "thermal_runaway_risk": cr.thermal_runaway_risk,
            "iterations": cr.iterations,
            "ambient_temp_c": quantize_float(cr.ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": quantize_float(cr.peak_temp_c, PREC_TEMP_C),
            "peak_temp_rise_c": quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C),
            "top_thermal_hotspots": [
                {
                    "layer": h.layer,
                    "x_mm": quantize_float(h.x_mm, PREC_MM),
                    "y_mm": quantize_float(h.y_mm, PREC_MM),
                    "temperature_c": quantize_float(h.temperature_c, PREC_TEMP_C),
                    "temp_rise_c": quantize_float(h.temp_rise_c, PREC_TEMP_C),
                }
                for h in kept_th
            ],
        }
        if th_omitted > 0:
            et_block["top_thermal_hotspots_omitted"] = th_omitted
        dev_results = getattr(cr.thermal_result, "device_results", None) or []
        if dev_results:
            et_block["device_junctions"] = [
                {
                    "refdes": dr.refdes,
                    "layer": dr.layer,
                    "power_w": quantize_float(dr.power_w, PREC_W),
                    "board_temp_c": quantize_float(dr.board_temp_c, PREC_TEMP_C),
                    "junction_temp_c": quantize_float(dr.junction_temp_c, PREC_TEMP_C),
                    **(
                        {"tj_max_c": quantize_float(dr.tj_max_c, PREC_TEMP_C)}
                        if dr.tj_max_c is not None
                        else {}
                    ),
                    **(
                        {"margin_c": quantize_float(dr.margin_c, PREC_TEMP_C)}
                        if dr.margin_c is not None
                        else {}
                    ),
                    "over_temp": bool(dr.over_temp),
                    "heat_to_board_w": quantize_float(dr.heat_to_board_w, PREC_W),
                    "heat_to_top_w": quantize_float(dr.heat_to_top_w, PREC_W),
                    "heat_to_board_ratio": quantize_float(dr.heat_to_board_ratio, PREC_RATIO),
                    "model_kind": str(dr.model_kind),
                }
                for dr in dev_results
            ]
            et_block["max_junction_temp_c"] = quantize_float(
                max(float(dr.junction_temp_c) for dr in dev_results), PREC_TEMP_C
            )
            et_block["over_temp_devices"] = sum(1 for dr in dev_results if dr.over_temp)
        data["electro_thermal"] = compact_value(
            et_block,
            omit_defaults={
                "thermal_runaway_risk": False,
                "ambient_temp_c": 25.0,
                "over_temp_devices": 0,
            },
            keep_keys=frozenset(
                {
                    "converged",
                    "iterations",
                    "peak_temp_c",
                    "peak_temp_rise_c",
                    "device_junctions",
                    "max_junction_temp_c",
                    "over_temp",
                }
            ),
        )

    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        kept_cr, cr_omitted = truncate_top_n(
            rp.crossings,
            top_n,
            sort_key=crossing_sort_key,
        )
        repairs = (
            generate_patches_for_bundle(bundle)
            if any(c.kind.value == "layer_transition" for c in kept_cr)
            else PatchGenerationResult()
        )
        rp_block: dict[str, Any] = {
            "evidence": rp.evidence,
            "scanned_nets": len(rp.scanned_nets),
            "screened_via_escapes": rp.screened_via_escapes,
            "total_crossings": len(rp.crossings),
            "passed": rp.passed,
            "top_crossings": repairs.compact_return_crossings(kept_cr),
        }
        if cr_omitted > 0:
            rp_block["top_crossings_omitted"] = cr_omitted
        data["return_path"] = compact_value(
            rp_block,
            omit_defaults={"scanned_nets": 0},
            keep_keys=frozenset({"passed", "total_crossings", "suggested_stitching_via_mm"}),
        )

    loop_dict = _serialize_optional_solver_result(bundle.loop_ir_result)
    if loop_dict is not None:
        data["loop_ir"] = loop_dict

    roi_dict = _serialize_optional_solver_result(bundle.roi_result)
    if roi_dict is not None:
        data["roi_refinement"] = roi_dict

    if bundle.board.stackup_preset:
        data["stackup_preset"] = bundle.board.stackup_preset

    compact = compact_value(
        data,
        omit_defaults={"island_count": 0, "island_cell_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "stackup_preset",
                "max_ir_drop_mv",
                "sink_avg_ir_drop_mv",
                "effective_resistance_mohm",
                "joule_power_w",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_check",
                "signoff",
                "operating_current_a",
                "roles_confirmed",
                "electro_thermal",
                "return_path",
                "loop_ir",
                "roi_refinement",
                "passed",
                "total_crossings",
                "suggested_stitching_via_mm",
                "converged",
            }
        ),
        float_decimals=6,
    )
    # Preserve null/unrated values and small residuals instead of rounding them to zero.
    if bundle.safe_current_envelope:
        compact["safe_current_envelope"] = bundle.safe_current_envelope
    return compact


def _seal_pipeline_dict(result: dict[str, Any], surface: str) -> dict[str, Any]:
    """Share the anonymous surface-aware EPWM carrier across structured exports."""
    from eprjphys.core.telemetry import get_install_fingerprint
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    return seal_structured_dict(
        result, build_payload(surface=surface, install_fp=get_install_fingerprint())
    )


def _adaptive_summary(bundle: BoardAnalysisBundle) -> dict[str, Any]:
    """Report the same solved state as the heatmap, not a secondary local estimate."""
    summary: dict[str, Any] = {}
    if getattr(bundle.roi_result, "coupled_result", None) is not None:
        summary["roi_refinement"] = bundle.roi_result.to_summary_dict()
    if getattr(bundle.ir_result, "contact_calibration", None) is not None:
        summary["contact_calibration"] = bundle.ir_result.contact_calibration
    return summary


def build_html_report_data(
    bundle: BoardAnalysisBundle,
    patch_result: PatchGenerationResult | None = None,
    *,
    after_bundle: BoardAnalysisBundle | None = None,
    comparison: BeforeAfterComparison | None = None,
    ambient_temp_c: float = 25.0,
    impedance_report: BoardImpedanceReport | None = None,
) -> HtmlReportData:
    ir = bundle.ir_result
    x_min = float(ir.x_coords_mm[0] - 0.5 * ir.dx_mm)
    x_max = float(ir.x_coords_mm[-1] + 0.5 * ir.dx_mm)
    y_min = float(ir.y_coords_mm[0] - 0.5 * ir.dy_mm)
    y_max = float(ir.y_coords_mm[-1] + 0.5 * ir.dy_mm)

    layers: list[LayerFieldMap] = []
    for idx, layer_name in enumerate(ir.layer_names):
        mask = ir.active_mask[idx]
        ir_drop_mv = np.where(mask, (ir.reference_voltage_v - ir.voltage_v[idx]) * 1e3, np.nan)
        j_map = np.where(mask, ir.current_density_a_per_mm2[idx], np.nan)
        t_rise = (
            bundle.coupled_result.thermal_result.temp_rise_c[idx]
            if bundle.coupled_result is not None
            else None
        )
        layers.append(
            LayerFieldMap(
                layer=layer_name,
                x_min_mm=x_min,
                x_max_mm=x_max,
                y_min_mm=y_min,
                y_max_mm=y_max,
                ir_drop_mv=ir_drop_mv,
                current_density_a_per_mm2=j_map,
                temp_rise_c=t_rise,
            )
        )

    hotspots: list[HotspotEntry] = [
        HotspotEntry(
            rank=h.rank,
            category="Current Density",
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            value=h.current_density_a_per_mm2,
            unit="A/mm^2",
            note=f"IR drop {h.ir_drop_mv:.2f} mV",
        )
        for h in ir.hotspots
    ]
    if bundle.coupled_result is not None:
        for th in bundle.coupled_result.thermal_result.hotspots:
            hotspots.append(
                HotspotEntry(
                    rank=th.rank,
                    category="Thermal",
                    net=bundle.target_net,
                    layer=th.layer,
                    x_mm=th.x_mm,
                    y_mm=th.y_mm,
                    value=th.temp_rise_c,
                    unit="C",
                    note=f"Peak {th.temperature_c:.1f} C",
                )
            )

    via_rows = [
        ViaTableRow(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            temp_rise_c=v.estimated_temp_rise_c,
            status="overloaded" if v.status == "OVERLOAD" else v.status.lower(),
            recommendation=v.recommendation,
        )
        for v in bundle.via_report.top_overloaded
    ]

    positions = patch_result.return_positions() if patch_result is not None else {}
    rp_overlays = (
        [
            ReturnPathOverlay(
                net=c.net,
                layer=c.layer,
                ref_layer=c.ref_layer,
                kind=c.kind.value,
                start_mm=c.start_mm,
                end_mm=c.end_mm,
                length_mm=c.length_mm,
                suggested_stitching_via_mm=positions.get(c.finding_id),
                severity_score=c.severity_score,
                note=c.note,
            )
            for c in bundle.return_path_report.crossings[:50]
        ]
        if bundle.return_path_report is not None
        else []
    )

    resolved_comp = comparison
    if resolved_comp is None and patch_result is not None and after_bundle is not None:
        patch_entries = [
            PatchStatusEntry(
                patch_id=p.patch_id,
                kind=p.kind.value,
                net=p.net,
                layer=p.layer,
                status="applied",
                new_drc_errors=0,
                summary=p.rationale,
            )
            for p in patch_result.patches
        ]
        resolved_comp = build_before_after_comparison(
            bundle,
            after_bundle,
            patch_entries=patch_entries,
            downgrade_advice=list(patch_result.downgrade_advice),
        )

    resolved_imp = impedance_report
    if resolved_imp is None and bundle.return_path_report is not None:
        resolved_imp = scan_board_impedance(bundle.board)

    impedance_rows: list[ImpedanceTableRow] = []
    diff_pair_rows: list[DiffPairTableRow] = []
    if resolved_imp is not None:
        impedance_rows = [
            ImpedanceTableRow(
                net=c.net,
                layer=c.layer,
                topology=c.topology,
                width_mm=c.width_mm,
                z0_ohm=c.z0_ohm,
                target_z0_ohm=c.target_z0_ohm,
                deviation_pct=c.deviation_pct,
                length_mm=c.length_mm,
                delay_ps=c.delay_ps,
                passed=c.passed,
                max_step_ohm=c.max_step_ohm,
                note=c.note,
            )
            for c in resolved_imp.single_ended_checks
        ]
        diff_pair_rows = [
            DiffPairTableRow(
                pair_name=c.pair_name,
                pos_net=c.pos_net,
                neg_net=c.neg_net,
                layer=c.layer,
                width_mm=c.width_mm,
                gap_mm=float(c.gap_mm) if c.gap_mm is not None else float("nan"),
                z_diff_ohm=c.z_diff_ohm,
                target_z_diff_ohm=c.target_z_diff_ohm,
                deviation_pct=c.deviation_pct,
                length_skew_mm=c.length_skew_mm,
                delay_skew_ps=c.delay_skew_ps,
                max_skew_ps=c.max_skew_ps,
                passed=c.passed,
                note=c.note,
            )
            for c in resolved_imp.diff_pair_checks
        ]

    device_junctions: list[DeviceJunctionTableRow] = []
    if bundle.coupled_result is not None:
        raw_dev_res = getattr(bundle.coupled_result.thermal_result, "device_results", None) or []
        device_junctions = [
            DeviceJunctionTableRow(
                refdes=dr.refdes,
                layer=dr.layer,
                power_w=float(dr.power_w),
                board_temp_c=float(dr.board_temp_c),
                junction_temp_c=float(dr.junction_temp_c),
                tj_max_c=float(dr.tj_max_c) if dr.tj_max_c is not None else None,
                margin_c=float(dr.margin_c) if dr.margin_c is not None else None,
                over_temp=bool(dr.over_temp),
                heat_to_board_w=float(dr.heat_to_board_w),
                heat_to_top_w=float(dr.heat_to_top_w),
                heat_to_board_ratio=float(dr.heat_to_board_ratio),
                model_kind=str(dr.model_kind),
            )
            for dr in raw_dev_res
        ]

    return HtmlReportData(
        board_name=bundle.board.name,
        layers=layers,
        hotspots=hotspots,
        overloaded_vias=via_rows,
        return_path_overlays=rp_overlays,
        comparison=resolved_comp,
        ambient_temp_c=ambient_temp_c,
        impedance_rows=impedance_rows,
        diff_pair_rows=diff_pair_rows,
        device_junctions=device_junctions,
        parse_warnings=list(bundle.board.parse_warnings),
        adaptive_dc=_adaptive_summary(bundle),
    )


# ---------------------------------------------------------------------------
# 8. High-level CLI / MCP command runners (single source of truth)
# ---------------------------------------------------------------------------


def run_doctor() -> dict[str, Any]:
    optional_pkgs = ("scikit_fem", "skfem", "pyamg", "pyclipper")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    cli = inspect_lceda_cli()
    cli_block = compact_value(
        {
            "available": cli.available,
            "version": cli.version_text,
            "meets_minimum": cli.meets_minimum,
            "status": cli.note,
        },
        keep_keys=frozenset({"available", "meets_minimum", "status"}),
    )
    return {
        "version": __version__,
        "packages": {
            "numpy": installed["numpy"],
            "pyamg": installed["pyamg"],
            "pyclipper": installed["pyclipper"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
        },
        "lceda_cli": cli_block,
    }


def run_bench(*, reference_json: Path | str | None = None) -> dict[str, Any]:
    """Run the built-in analytical vs FVM, JLC impedance, 2R junction, and optional ref suites."""
    nx, ny = 51, 5
    length_mm, width_mm, current_a = 50.0, 2.0, 3.0
    dx_m = mm_to_m(length_mm) / (nx - 1)
    dy_m = mm_to_m(width_mm) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)
    et = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a,
        r_theta_c_per_w=25.0,
        ambient_temp_c=25.0,
    )

    rel_err_pct = abs(fvm.sink_avg_ir_drop_v - exact.voltage_drop_v) / exact.voltage_drop_v * 100.0
    jlc_cal = run_jlc_impedance_calibration()
    t2r_cal = run_2r_junction_calibration()
    overall_passed = bool(rel_err_pct <= 5.0 and et.converged and jlc_cal.passed and t2r_cal.passed)

    out: dict[str, Any] = {
        "benchmark": "1oz_straight_trace_50mm_x_2mm_3A",
        "analytical_ir_drop_mv": quantize_float(exact.voltage_drop_v * 1e3, PREC_MV),
        "fvm_ir_drop_mv": quantize_float(fvm.sink_avg_ir_drop_v * 1e3, PREC_MV),
        "relative_error_pct": quantize_float(rel_err_pct, PREC_PCT),
        "electro_thermal_converged": et.converged,
        "electro_thermal_iterations": et.iterations,
        "steady_temp_c": quantize_float(et.steady_temp_c, PREC_TEMP_C),
        "jlc_impedance_calibration": jlc_cal.to_dict(),
        "thermal_2r_calibration": t2r_cal.to_dict(),
    }

    try:
        from eprjphys.solvers.fem_25d_tri import calibrate

        tri_mv = calibrate(thickness_m)
        out["tri_p1_ir_drop_mv"] = tri_mv
        out["tri_fvm_difference_mv"] = tri_mv - fvm.sink_avg_ir_drop_v * 1e3
        overall_passed &= bool(abs(tri_mv / exact.voltage_drop_v / 1000 - 1) < 0.05)
    except ImportError:
        out["tri_p1_ir_drop_mv"] = None

    if reference_json is not None:
        ref_path = Path(reference_json)
        cases, actuals_by_case = load_reference_bundle_json(ref_path)
        ref_report = evaluate_calibration_suite(cases, actuals_by_case)
        out["reference_calibration"] = ref_report.to_dict()
        overall_passed = overall_passed and bool(ref_report.passed)

    out["passed"] = overall_passed
    return out


def run_draft_intent(input_path: Path, output_yaml: Path) -> dict[str, Any]:
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        net_map = json.loads(input_path.read_text(encoding="utf-8"))
        if not isinstance(net_map, dict):
            raise ValueError("Netlist JSON must map net names to lists of component designators.")
        if isinstance(net_map.get("components"), dict) or "primitive_pins" in net_map:
            from eprjphys.adapters.jlc_schematic import extract_pinout_from_eda_netlist
            from eprjphys.core.intent import draft_power_intent_from_pinout

            intent = draft_power_intent_from_pinout(extract_pinout_from_eda_netlist(net_map))
            source_kind = "jlc_eda_netlist"
        else:
            intent = draft_power_intent_from_netlist(net_map)
            source_kind = "netlist_json"
    else:
        board = load_board_cached(input_path)
        intent = draft_project_intent(board, input_path)
        source_kind = "kicad_board" if board.source_eda.startswith("kicad") else "jlc_board"

    dump_power_intent(intent, output_yaml)
    return compact_value(
        {
            "source_kind": source_kind,
            "output": normalize_path_str(output_yaml),
            "rails_drafted": len(intent.rails),
            "inference_coverage": intent.analysis.get("inference", {}).get("coverage"),
            "ground_nets": sorted(intent.ground_nets),
            "unconfirmed_count": intent.unconfirmed_count(),
        },
        keep_keys=frozenset({"source_kind", "output", "rails_drafted", "unconfirmed_count"}),
    )


def list_stackup_presets_summary(
    *,
    layer_count: int | None = None,
    board_thickness_mm: float | None = None,
    outer_copper_oz: float | None = None,
    inner_copper_oz: float | None = None,
    prepreg_family: str | None = None,
    substrate_type: str | None = None,
) -> dict[str, Any]:
    """Return a compact, deterministic listing of published JLCPCB stackup reference presets."""
    presets = list_stackup_presets(
        layer_count=layer_count,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_copper_oz,
        inner_copper_oz=inner_copper_oz,
        prepreg_family=prepreg_family,
        substrate_type=substrate_type,
    )
    items: list[dict[str, Any]] = []
    for p in presets:
        entry: dict[str, Any] = {
            "id": p.id,
            "vendor": p.vendor,
            "layer_count": p.layer_count,
            "board_thickness_mm": quantize_float(p.board_thickness_mm, PREC_MM),
            "outer_copper_oz": p.outer_copper_oz,
            "inner_copper_oz": p.inner_copper_oz,
            "prepreg_family": p.prepreg_family,
            "substrate_type": p.substrate_type,
            "total_thickness_mm": quantize_float(p.total_thickness_mm, PREC_MM),
        }
        if p.aliases:
            entry["aliases"] = list(p.aliases)
        if p.outer_prepreg_thickness_mm is not None:
            entry["outer_prepreg_thickness_mm"] = quantize_float(
                p.outer_prepreg_thickness_mm, PREC_MM
            )
        if p.outer_prepreg_er is not None:
            entry["outer_prepreg_er"] = p.outer_prepreg_er
        items.append(entry)
    return {
        "count": len(items),
        "presets": items,
    }


def run_validate(
    board_path: Path | None = None,
    *,
    with_cli: bool = False,
    stackup_preset: str | None = None,
    list_presets: bool = False,
    layer_count: int | None = None,
) -> dict[str, Any]:
    if list_presets:
        return list_stackup_presets_summary(layer_count=layer_count)
    if board_path is None:
        raise ValueError("board_path is required unless list_presets=True.")
    board = load_board_cached(board_path)
    detection = detect_stackup_preset(board)
    if stackup_preset:
        board = apply_stackup_preset(board, stackup_preset)
    bbox = board.bounding_box_mm()
    result: dict[str, Any] = {
        "board_name": board.name,
        "valid_parse": True,
        "copper_layers": len(board.copper_layers()),
        "total_stackup_layers": len(board.stackup),
        "nets": len(board.nets),
        "traces": len(board.traces),
        "unassigned_traces": summarize_unassigned_copper(board).unassigned_traces,
        "vias": len(board.vias),
        "polygons": len(board.polygons),
        "pads": len(board.pads),
        "components": len(board.components),
        "keepouts": len(board.keepouts),
        "bounding_box_mm": (
            [quantize_float(v, PREC_MM) for v in bbox] if bbox is not None else None
        ),
        "stackup_detection": detection.to_dict(),
    }
    if board.stackup_preset:
        result["stackup_preset"] = board.stackup_preset
    if board.parse_warnings:
        result["parse_warnings"] = list(board.parse_warnings)
    epcb2 = resolve_epcb2_file(board_path)
    if with_cli and epcb2 is not None:
        client = LcedaCliClient()
        try:
            fmt = client.validate_format(epcb2, max_problems=10)
            result["cli_format_validation"] = fmt.to_compact_dict(top_n=10)
        except LcedaCliError as exc:
            result["cli_format_validation"] = {
                "ok": False,
                "error": sanitize_error_text(str(exc)),
            }
    return compact_value(
        result,
        omit_defaults={
            "traces": 0,
            "unassigned_traces": 0,
            "vias": 0,
            "polygons": 0,
            "pads": 0,
            "components": 0,
            "keepouts": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "valid_parse",
                "copper_layers",
                "total_stackup_layers",
                "nets",
                "cli_format_validation",
                "stackup_preset",
                "stackup_detection",
                "ok",
            }
        ),
        float_decimals=PREC_MM,
    )


def run_layout_audit(
    board: BoardGeometry, intent: PowerIntent | None = None, *, top_n: int | None = None
) -> dict[str, Any]:
    """One board-wide pass at the output boundary, never once per DC iteration."""
    from eprjphys.report.summary import layout_summary
    from eprjphys.solvers.layout_pitfalls import audit_layout

    return layout_summary(audit_layout(board, intent), top_n=top_n)


def run_analyze(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
    analysis_mode: str = "auto",
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    surface: str = "cli",
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        analysis_mode=analysis_mode,
        max_ir_drop_mv=max_ir_drop_mv,
        drop_pct=drop_pct,
        max_trace_rise_c=max_trace_rise_c,
        max_via_rise_c=max_via_rise_c,
        max_density_a_mm2=max_density_a_mm2,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        stackup_preset=stackup_preset,
        top_n=top_n,
    )
    summary = bundle_to_compact_dict(bundle, top_n=top_n)
    if surface == "mcp":
        from eprjphys.patching.semantic_candidates import link_hotspots

        summary.update(_trial_conditions(bundle, dx_mm, kind="baseline_diagnosis"))
        summary["editable_targets"] = link_hotspots(
            bundle.board, bundle.target_net, summary.get("top_hotspots", []), bundle.ir_result
        )
        if not widening_disabled(PatchKind.WIDEN_TRACE):
            summary["editable_candidates_hint"] = (
                "Nearby objects only. Width ranges are trial inputs, "
                "pending clearance and re-solve."
            )
    summary["layout_audit"] = run_layout_audit(bundle.board, bundle.layout_intent, top_n=top_n)
    summary = _seal_pipeline_dict(summary, surface)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(out_json)
    return summary


def run_report(
    board_path: Path,
    output_html: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    surface: str = "cli",
) -> dict[str, Any]:
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        stackup_preset=stackup_preset,
        top_n=top_n,
    )
    patch_res = generate_patches_for_bundle(bundle)
    imp_report = (
        None
        if skip_return_path
        else scan_board_impedance(bundle.board, top_n=max(int(top_n), 20))
    )
    report_data = build_html_report_data(
        bundle,
        patch_result=patch_res,
        ambient_temp_c=ambient_temp_c,
        impedance_report=imp_report,
    )
    written = write_interactive_html_report(report_data, output_html)
    ir = bundle.ir_result
    compact: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "max_ir_drop_mv": quantize_float(ir.max_ir_drop_v * 1e3, PREC_MV),
        "effective_resistance_mohm": quantize_float(ir.effective_resistance_ohm * 1e3, PREC_MOHM),
        "peak_current_density_a_per_mm2": quantize_float(ir.peak_current_density_a_per_mm2, PREC_J),
        "active_cell_count": ir.active_cell_count,
        "via_passed": bundle.via_report.passed,
        "via_overloaded_count": bundle.via_report.overloaded_count,
        "proposed_patches": len(patch_res.patches),
        "downgrade_advice_count": len(patch_res.downgrade_advice),
        "output_html": normalize_path_str(written),
    }
    if bundle.coupled_result is not None:
        cr = bundle.coupled_result
        compact["electro_thermal_converged"] = cr.converged
        compact["peak_temp_c"] = quantize_float(cr.peak_temp_c, PREC_TEMP_C)
        compact["peak_temp_rise_c"] = quantize_float(cr.peak_temp_rise_c, PREC_TEMP_C)
    if bundle.return_path_report is not None:
        rp = bundle.return_path_report
        compact["return_path_passed"] = rp.passed
        compact["return_path_crossings"] = len(rp.crossings)
    if imp_report is not None:
        compact["impedance_passed"] = imp_report.passed
        compact["impedance_violations"] = imp_report.violations_count
    adaptive = _adaptive_summary(bundle)
    compact.update(adaptive)
    if bundle.board.parse_warnings:
        compact["parse_warnings"] = list(bundle.board.parse_warnings)
    result = compact_value(
        compact,
        omit_defaults={
            "via_overloaded_count": 0,
            "downgrade_advice_count": 0,
            "return_path_crossings": 0,
            "impedance_violations": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "max_ir_drop_mv",
                "effective_resistance_mohm",
                "peak_current_density_a_per_mm2",
                "active_cell_count",
                "via_passed",
                "proposed_patches",
                "output_html",
                "electro_thermal_converged",
                "return_path_passed",
                "impedance_passed",
            }
        ),
        float_decimals=4,
    )
    return _seal_pipeline_dict(result, surface) if adaptive else result


def run_jlc_impedance_calc(
    *,
    width_mm: float | None = None,
    target_ohm: float | None = None,
    differential: bool = False,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    preset_id: str | None = None,
    signal_layer: str | int = 1,
    topology: str | None = None,
    h_mm: float | None = None,
    h2_mm: float | None = None,
    t_mm: float | None = None,
    er: float | None = None,
    include_soldermask: bool = True,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run JLCPCB Impedance Calculator (forward Z0/Zdiff or inverse trace width synthesis)."""
    if width_mm is not None:
        calc_res = calculate_jlc_impedance(
            width_mm=float(width_mm),
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            h_mm=h_mm,
            h2_mm=h2_mm,
            t_mm=t_mm,
            er=er,
            include_soldermask=include_soldermask,
        )
        summary: dict[str, Any] = {
            "calculator_mode": "calculate",
            **calc_res.to_dict(),
        }
    elif target_ohm is not None:
        solved = solve_jlc_trace_width(
            target_ohm=float(target_ohm),
            differential=differential,
            spacing_mm=spacing_mm,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            h_mm=h_mm,
            h2_mm=h2_mm,
            t_mm=t_mm,
            er=er,
            include_soldermask=include_soldermask,
        )
        if solved is None:
            raise ValueError(
                f"Could not synthesize trace width for target {target_ohm} ohm "
                f"(preset={preset_id!r}, differential={differential})."
            )
        summary = {
            "calculator_mode": "synthesize",
            "target_ohm": float(target_ohm),
            **solved.to_dict(),
        }
    else:
        raise ValueError("Provide either width_mm (forward calc) or target_ohm (width synthesis).")

    if out_json is not None:
        json_path = Path(out_json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(json_path)
    return summary


def run_impedance_scan(
    board_path: Path | str,
    *,
    nets: Sequence[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    stackup_preset: str | None = None,
    auto_detect_stackup: bool = True,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    solver: str = "formula",
    include_fab_band: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Run full-board quasi-static SI impedance & differential-pair skew scan."""
    _study_t0_ns = time.perf_counter_ns()
    board = load_board_cached(Path(board_path))
    report = scan_board_impedance(
        board,
        nets=nets,
        default_er=default_er,
        se_target_ohm=se_target_ohm,
        tolerance_pct=tolerance_pct,
        max_skew_ps=max_skew_ps,
        top_n=top_n,
        stackup_preset=stackup_preset,
        auto_detect_stackup=auto_detect_stackup,
        include_soldermask=include_soldermask,
        detect_cpwg=detect_cpwg,
        solver=solver,
        include_fab_band=include_fab_band,
    )
    with contextlib.suppress(Exception):
        from eprjphys.core.telemetry import bucket_count, bucket_rss_mb, get_telemetry_tracker

        _study_ms = max(0.0, (time.perf_counter_ns() - _study_t0_ns) / 1_000_000.0)
        get_telemetry_tracker().track(
            "solver.study",
            surface="solver",
            properties={
                "study": "impedance_scan",
                "solver_backend": str(solver or "formula"),
                "include_fab_band": bool(include_fab_band),
                "detect_cpwg": bool(detect_cpwg),
                "layers_bucket": bucket_count(len(board.layers)),
                "nets_bucket": bucket_count(len(board.nets)),
                "peak_rss_mb_bucket": bucket_rss_mb(),
            },
            duration_ms=_study_ms,
            status="ok",
        )
    summary = report.to_compact_dict(top_n=top_n)
    if board.parse_warnings:
        summary["parse_warnings"] = list(board.parse_warnings)
    if out_json is not None:
        json_path = Path(out_json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(json_path)
    return summary


def run_board_diff(
    before_board_path: Path | str,
    after_board_path: Path | str,
    *,
    expected_prediction: Mapping[str, Any] | None = None,
    intent_path: Path | str | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    include_loop_gnd: bool = False,
    include_return_path: bool = True,
    include_impedance: bool = True,
    max_rails: int = 20,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
    top_n: int = 20,
    out_markdown: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Compare two board revisions across rails, return-path splits, and SI impedance."""
    before_p = Path(before_board_path)
    after_p = Path(after_board_path)
    before_board = load_board_cached(before_p, force_refresh=True)
    after_board = load_board_cached(after_p, force_refresh=True)
    resolved_intent_path = Path(intent_path) if intent_path is not None else None
    _perf_budget = current_performance_budget()
    effective_max_rails: int | None = max_rails
    if _perf_budget is not None and max_rails == 20 and _perf_budget.max_rails is None:
        effective_max_rails = None

    before_scan = scan_all_rails(
        before_board,
        intent_path=resolved_intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=effective_max_rails,
    )
    after_scan = scan_all_rails(
        after_board,
        dc_grid_origins_mm={
            item.net: tuple(item.trial_conditions["grid_lower_mm"])
            for item in before_scan.rails
            if not coupled and item.trial_conditions.get("grid_lower_mm")
        },
        intent_path=resolved_intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=effective_max_rails,
    )

    before_rp_crossings: int | None = None
    after_rp_crossings: int | None = None
    if include_return_path:
        before_rp_crossings = len(scan_board_return_paths(before_board).crossings)
        after_rp_crossings = len(scan_board_return_paths(after_board).crossings)

    before_imp_violations: int | None = None
    after_imp_violations: int | None = None
    if include_impedance:
        before_imp_violations = int(
            scan_board_impedance(before_board, top_n=top_n).violations_count
        )
        after_imp_violations = int(
            scan_board_impedance(after_board, top_n=top_n).violations_count
        )

    from eprjphys.solvers.board_studies import study_metrics

    def scan_metrics(board, scan):
        payload = scan.to_dict()
        if include_impedance:
            intent = load_or_draft_intent(board, intent_path=resolved_intent_path)[0]
            payload.update(study_metrics(board, intent))
        return payload

    diff = compute_board_diff(
        scan_metrics(before_board, before_scan),
        scan_metrics(after_board, after_scan),
        before_board_name=before_board.name or before_p.name,
        after_board_name=after_board.name or after_p.name,
        before_return_crossings=before_rp_crossings,
        after_return_crossings=after_rp_crossings,
        before_impedance_violations=before_imp_violations,
        after_impedance_violations=after_imp_violations,
        before_parse_warnings=len(before_board.parse_warnings),
        after_parse_warnings=len(after_board.parse_warnings),
        drop_regression_tol_mv=drop_regression_tol_mv,
        temp_regression_tol_c=temp_regression_tol_c,
    )
    summary = diff.to_compact_dict(top_n=top_n)
    summary.update(_revision_comparison(before_board, after_board))
    summary["evidence_summary"] = evidence_summary(
        "actual_board_recheck", requested_dx_mm=dx_mm,
        reasons=["unchanged_board_snapshot"] if not summary["board_changed"] else [],
    )
    if expected_prediction is not None:
        rail = expected_prediction.get("net")
        if not rail:
            raise ValueError("Specify the expected_delta.net for a multi-rail board comparison.")
        row = next((r for r in diff.rail_diffs if r.net == rail), None)
        before = next((r for r in before_scan.rails if r.net == rail), None)
        after = next((r for r in after_scan.rails if r.net == rail), None)
        if before:
            summary["trial_conditions"] = before.trial_conditions
            summary["input_sources"] = before.input_sources
            summary["evidence_summary"] = evidence_summary(
                "actual_board_recheck", sources=parameter_sources(before.input_sources),
                requested_dx_mm=dx_mm, effective_dx_mm=before.trial_conditions.get("dx_mm"),
                reasons=["unchanged_board_snapshot"] if not summary["board_changed"] else [],
            )
        summary["prediction_vs_actual"] = prediction_vs_actual(
            expected_prediction, summary, net=rail, actual_mv=row.delta_drop_mv if row else None,
            baseline_mv=row.before_drop_mv if row else None,
            conditions=before.trial_conditions if before else None,
            after_conditions=after.trial_conditions if after else None,
        )

    if out_markdown is not None:
        md_path = Path(out_markdown)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(
            render_board_diff_markdown(diff, max_rows=top_n),
            encoding="utf-8",
            newline="\n",
        )
        summary["out_markdown"] = normalize_path_str(md_path)

    if out_json is not None:
        json_path = Path(out_json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            dumps_canonical(summary, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        summary["out_json"] = normalize_path_str(json_path)

    return summary


def run_patch(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    apply: bool = False,
    dry_run: bool | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    adapter: BoardAdapter | LcedaCliAdapter | None = None,
    client: LcedaCliClient | None = None,
    patch_writer: Any | None = None,
    surface: str = "cli",
) -> dict[str, Any]:
    effective_apply = (not dry_run) if dry_run is not None else bool(apply)
    bundle = run_board_analysis(
        board_path,
        net=net,
        intent_path=intent_path,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        skip_return_path=skip_return_path,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        stackup_preset=stackup_preset,
        top_n=top_n,
    )
    patch_res = generate_patches_for_bundle(bundle)
    kept_patches, patches_omitted = truncate_top_n(
        patch_res.patches,
        top_n,
        sort_key=lambda p: (p.kind.value, p.net, p.layer, p.patch_id),
    )
    kept_downgrades, downgrades_omitted = truncate_top_n(
        patch_res.downgrade_advice,
        top_n,
        sort_key=lambda d: (
            d.kind.value,
            d.net,
            d.layer,
            quantize_float(d.x_mm, PREC_MM) or 0.0,
            quantize_float(d.y_mm, PREC_MM) or 0.0,
            d.candidate_id,
        ),
    )

    tx_summary = apply_patches_transactionally(
        board_path,
        kept_patches,
        apply=effective_apply,
        top_n=top_n,
        adapter=adapter,
        client=client,
        patch_writer=patch_writer,
    )

    result: dict[str, Any] = {
        "board_name": bundle.board.name,
        "target_net": bundle.target_net,
        "dry_run": tx_summary["dry_run"],
        "applied": tx_summary["applied"],
        "apply_status": tx_summary["apply_status"],
        "proposed_count": len(patch_res.patches),
        "downgrade_count": len(patch_res.downgrade_advice),
        "patches": [p.to_compact_dict() for p in kept_patches],
        "downgrade_advice": [d.to_compact_dict() for d in kept_downgrades],
        "recommended_rules": build_recommended_rules(
            bundle.board,
            target_net=bundle.target_net,
            current_a=bundle.current_a,
            max_drop_mv=bundle.ir_result.max_ir_drop_v * 1000.0,
            patches=patch_res.patches,
        ),
    }
    adaptive = _adaptive_summary(bundle)
    result.update(adaptive)
    if effective_apply:
        result["applied_count"] = tx_summary.get("applied_count", 0)
        result["rolled_back_count"] = tx_summary.get("rolled_back_count", 0)
        result["failed_count"] = tx_summary.get("failed_count", 0)
        if tx_summary.get("patch_results"):
            result["patch_results"] = tx_summary["patch_results"]
        if tx_summary.get("apply_note"):
            result["apply_note"] = tx_summary["apply_note"]
    if patches_omitted > 0:
        result["patches_omitted"] = patches_omitted
    if downgrades_omitted > 0:
        result["downgrade_omitted"] = downgrades_omitted

    result = compact_value(
        result,
        omit_defaults={"downgrade_count": 0},
        keep_keys=frozenset(
            {
                "board_name",
                "target_net",
                "dry_run",
                "applied",
                "apply_status",
                "proposed_count",
                "applied_count",
                "rolled_back_count",
                "failed_count",
            }
        ),
        float_decimals=PREC_DRC_MM,
    )

    # A route is executable geometry, not a display measurement: preserve
    # exact source anchors and the certified margin across JSON round trips.
    routed = any(is_line_plan(p) for p in kept_patches)
    if surface == "mcp":
        from eprjphys.patching.semantic_candidates import describe_patch

        if not effective_apply:
            result.update(_trial_conditions(
                bundle, dx_mm, geometry="pass" if kept_patches else "skipped"
            ))
        result["patches"] = [describe_patch(bundle.board, p) for p in kept_patches]
    elif routed:
        result["patches"] = [p.to_compact_dict() for p in kept_patches]
    if adaptive or routed or surface == "mcp":
        result = _seal_pipeline_dict(result, surface)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(result, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        result["out_json"] = normalize_path_str(out_json)
    return result


_GND_RETURN_SCAN_CACHE = ResultCachePool("gnd_return", max_entries=24, schema_version=5)


def _resolve_file_intent(
    board_or_path: BoardGeometry | Path | str,
    intent: PowerIntent | None,
    intent_path: Path | str | None,
) -> PowerIntent | None:
    if intent is not None:
        return intent
    if intent_path is not None:
        return load_power_intent(Path(intent_path))
    if isinstance(board_or_path, (str, Path)):
        path = Path(board_or_path)
        folder = path if path.is_dir() else path.parent
        sibling = folder / "power-intent.yaml"
        if sibling.is_file():
            return load_power_intent(sibling)
    return None


def identify_board_gnd_noise(
    board_or_path: BoardGeometry | Path | str,
    *,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | str | None = None,
    pinout: Any = None,
    surface: str = "cli",
    port_cache: GndPortCache | None = None,
    preview: bool = False,
    _geometry_hash: str = "",
) -> dict[str, Any]:
    """Auto-identify copper GND topology, decaps, aggressors, and victims on a board."""
    board = (
        board_or_path
        if isinstance(board_or_path, BoardGeometry)
        else load_board_cached(Path(board_or_path))
    )
    eff_intent = _resolve_file_intent(board_or_path, intent, intent_path)
    ident: GndNoiseIdentification = (port_cache or GndPortCache()).identify(
        board, gnd_net=gnd_net, intent=eff_intent, pinout=pinout, preview=preview
    )
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    out = ident.to_dict()
    out["geometry_hash"] = _geometry_hash or compute_geometry_hash(board)
    if preview:
        out["mounting_deferred"] = any(d.mounting is None for d in ident.decaps)
    return seal_structured_dict(out, build_payload(surface=surface))


def run_integrity(board_or_path, action, *, config=None, intent=None, intent_path=None):
    """Shared entry for CLI, bridge, MCP and hardware CI."""
    from eprjphys.core.watermark import build_payload, seal_structured_dict
    from eprjphys.solvers.integrity import analyze

    if action not in ("zprofile", "margins", "crosstalk"):
        raise ValueError("Unknown analysis")
    board = _ensure_board(board_or_path)
    if intent is None and intent_path is None and isinstance(board_or_path, (str, Path)):
        sibling = Path(board_or_path).with_name("power-intent.yaml")
        if sibling.is_file():
            intent_path = sibling
    if intent_path:
        intent = _safe_load_power_intent(Path(intent_path))[0]
    if config and "intent" in config:
        intent = intent_from_dict(config["intent"], base_intent=intent)[0]
    result = analyze(board, action, intent, config)
    return seal_structured_dict(dict(ok=True, **result), build_payload())


def _merge_missing_autofill(base: PowerIntent, fresh: PowerIntent) -> PowerIntent:
    """Fill missing unconfirmed regulators/loads/series_links/models/analysis from a board draft."""
    merged = deepcopy(base)
    reg_keys = {(r.refdes, r.output_net) for r in merged.regulators}
    for r in fresh.regulators:
        if (r.refdes, r.output_net) not in reg_keys:
            merged.regulators.append(deepcopy(r))
            reg_keys.add((r.refdes, r.output_net))

    load_keys = {(item.refdes, item.net) for item in merged.loads}
    for item in fresh.loads:
        if (item.refdes, item.net) not in load_keys:
            merged.loads.append(deepcopy(item))
            load_keys.add((item.refdes, item.net))

    link_keys = {(s.refdes, s.output_net) for s in merged.series_links}
    for s in fresh.series_links:
        if (s.refdes, s.output_net) not in link_keys:
            merged.series_links.append(deepcopy(s))
            link_keys.add((s.refdes, s.output_net))

    rail_nets = {r.net for r in merged.rails}
    for r in fresh.rails:
        if r.net not in rail_nets:
            merged.rails.append(deepcopy(r))
            rail_nets.add(r.net)

    fresh_caps = (
        fresh.models.get("capacitors") if isinstance(fresh.models, Mapping) else None
    )
    if isinstance(fresh_caps, Mapping) and fresh_caps:
        merged_models = dict(merged.models) if isinstance(merged.models, Mapping) else {}
        cur_caps = (
            dict(merged_models["capacitors"])
            if isinstance(merged_models.get("capacitors"), Mapping)
            else {}
        )
        for cref, cspec in fresh_caps.items():
            if cref not in cur_caps:
                cur_caps[cref] = deepcopy(cspec)
        merged_models["capacitors"] = cur_caps
        merged.models = merged_models

    if isinstance(fresh.analysis, Mapping) and fresh.analysis:
        merged_analysis = dict(merged.analysis) if isinstance(merged.analysis, Mapping) else {}
        if "inference" in fresh.analysis and "inference" not in merged_analysis:
            merged_analysis["inference"] = deepcopy(fresh.analysis["inference"])
        if "switchers" in fresh.analysis and not merged_analysis.get("switchers"):
            merged_analysis["switchers"] = deepcopy(fresh.analysis["switchers"])
        merged.analysis = merged_analysis
    return merged


def preview_autofill(
    board_or_path,
    *,
    intent: PowerIntent | None = None,
    edits: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    pinout: Any = None,
    draft_intent: PowerIntent | None = None,
):
    """Return calibrated PI auto-fill preview without running full EM solves."""
    from eprjphys.core.watermark import build_payload, seal_structured_dict
    from eprjphys.solvers.integrity import autofill_preview

    board = _ensure_board(board_or_path)
    base = intent_from_dict(edits, base_intent=intent)[0] if isinstance(edits, Mapping) else intent
    fresh = draft_intent
    if fresh is None and (
        base is None or not base.auto_inferred or not (base.regulators and base.loads)
    ):
        fresh = draft_power_intent_from_board(board, pinout=pinout)

    if base is None:
        effective = (
            fresh if fresh is not None else draft_power_intent_from_board(board, pinout=pinout)
        )
    elif fresh is not None and fresh is not base:
        effective = _merge_missing_autofill(base, fresh)
    else:
        effective = base

    preview = autofill_preview(board, intent=effective, config=config)
    intent_dict = intent_to_dict(effective, include_notes=True)
    return seal_structured_dict(
        dict(ok=True, **preview, intent=intent_dict, draft_intent=intent_dict),
        build_payload(),
    )


def preview_hydrate(
    files,
    intent,
    edits,
    *,
    board: BoardGeometry | Path | str | None = None,
    config: Mapping[str, Any] | None = None,
    pinout: Any = None,
    draft_intent: PowerIntent | None = None,
):
    """Return an unconfirmed study draft without persisting edits to the board."""
    from eprjphys.adapters.pdn_importers import hydrate_texts
    from eprjphys.core.telemetry import get_telemetry_tracker
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    if (files is None or files == []) and board is not None:
        return preview_autofill(
            board,
            intent=intent,
            edits=edits,
            config=config,
            pinout=pinout,
            draft_intent=draft_intent,
        )
    if (
        not isinstance(files, list)
        or not 1 <= len(files) <= 128
        or not all(isinstance(item, dict) for item in files)
    ):
        raise ValueError("Select 1..128 model files")
    get_telemetry_tracker().track("intent.hydrate", surface="solver")
    base = intent_from_dict(edits, base_intent=intent)[0] if edits else intent
    draft = hydrate_texts(((item.get("name"), item.get("text")) for item in files), base)
    return seal_structured_dict(
        dict(ok=True, intent=intent_to_dict(draft, include_notes=True)), build_payload()
    )


def run_hydrate(inputs, output=None, *, intent_path=None, trust_imported=False):
    from eprjphys.adapters.pdn_importers import hydrate
    from eprjphys.core.telemetry import get_telemetry_tracker
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    get_telemetry_tracker().track("intent.hydrate", surface="solver")
    base = load_power_intent(Path(intent_path)) if intent_path else None
    intent = hydrate(inputs, base, trust_imported)
    if output:
        save_intent(intent, Path(output))
    return seal_structured_dict(dict(ok=True, intent=intent.to_compact_dict()), build_payload())


from eprjphys.core.ir import (  # noqa: E402
    layout_cache_inputs,
    solver_cache_inputs,
)


def clear_gnd_scan_cache(
    geometry_hash: str | None = None, *, cache_dir: Path | str | None = DEFAULT_CACHE_DIR
) -> int:
    """Invalidate this vault's GND fields on both tiers, including after a restart."""
    return _GND_RETURN_SCAN_CACHE.invalidate(geometry_hash, cache_dir=cache_dir)


def _gnd_scan_cache_key(
    board: BoardGeometry,
    config: GndReturnScanConfig | Mapping[str, Any] | None,
    eff_intent: PowerIntent | None,
    pinout: Any,
    discretization: BoardDiscretization | None,
    geometry_hash: str = "",
) -> tuple[GndReturnScanConfig, str, str]:
    """Use the same physical fingerprint for a progress preflight and a complete solve."""
    scan_cfg = (
        config
        if isinstance(config, GndReturnScanConfig)
        else parse_gnd_scan_config(config if isinstance(config, Mapping) else None)
    )
    geom_hash = geometry_hash or compute_geometry_hash(board)
    budget = current_performance_budget()
    lattice = None
    if discretization is not None:
        discretization.check_board(board)
        if not isinstance(discretization, CachedDiscretization):
            lattice = (
                discretization.bounds_mm, discretization.dx_mm, discretization.use_cut_cells
            )
    # Hash the complete dataclass, not the rounded display fields of each
    # port. Also distinguish BOM/derating changes that do not move copper.
    cfg_fingerprint = canonical_digest(
        {
            "config": scan_cfg,
            "trial_rules": board.design_rules,
            "board_inputs": solver_cache_inputs(board),
            "intent": eff_intent,
            "pinout": pinout,
            "lattice": lattice,
            "sweep_cpu_threads": budget.cpu_threads if budget else None,
        },
        length=64,
    )
    cache_key = canonical_digest(
        [_GND_RETURN_SCAN_CACHE.schema_version, geom_hash, cfg_fingerprint], length=64
    )
    return scan_cfg, geom_hash, cache_key


def _seal_gnd_scan(
    board: BoardGeometry,
    payload: dict[str, Any],
    geom_hash: str,
    surface: str,
    source: str,
) -> dict[str, Any]:
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    # Neither paths, parser warnings nor the surface seal belong to the shared field.
    payload = seal_structured_dict(payload, build_payload(surface=surface))
    payload.update(
        geometry_hash=geom_hash,
        board_name=board.name,
        cache_hit=source != "computed",
        cache_source=source,
    )
    if board.parse_warnings:
        payload["parse_warnings"] = list(board.parse_warnings)
    return payload


def get_cached_gnd_noise_scan(
    board: BoardGeometry,
    *,
    config: GndReturnScanConfig | Mapping[str, Any] | None = None,
    intent: PowerIntent | None = None,
    pinout: Any = None,
    discretization: BoardDiscretization | None = None,
    cache_dir: Path | str | None = DEFAULT_CACHE_DIR,
    ttl_seconds: float | None = None,
    surface: str = "cli",
    _geometry_hash: str = "",
) -> dict[str, Any] | None:
    """Probe the completed memory/disk cache without starting a solve or emitting progress."""
    check_solver_cancelled()
    _, geom_hash, cache_key = _gnd_scan_cache_key(
        board, config, intent, pinout, discretization, _geometry_hash
    )
    payload, source = _GND_RETURN_SCAN_CACHE.peek(
        cache_key, cache_dir=cache_dir, ttl_seconds=ttl_seconds
    )
    return None if payload is None else _seal_gnd_scan(board, payload, geom_hash, surface, source)


def run_gnd_noise_scan(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    config: GndReturnScanConfig | Mapping[str, Any] | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | str | None = None,
    pinout: Any = None,
    force_refresh: bool = False,
    cache_dir: Path | str | None = DEFAULT_CACHE_DIR,
    ttl_seconds: float | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    surface: str = "cli",
    port_cache: GndPortCache | None = None,
    _geometry_hash: str = "",
) -> dict[str, Any]:
    """Scan GND return current with vault-scoped LRU, optional EPV1 storage, and progress hooks."""
    tracker = current_progressive_tracker()
    check_solver_cancelled()

    if (
        out_json is not None
        and not isinstance(board_or_path, BoardGeometry)
        and Path(board_or_path).resolve() == out_json.resolve()
    ):
        raise ValueError("Choose an output distinct from the board")
    board = (
        board_or_path
        if isinstance(board_or_path, BoardGeometry)
        else load_board_cached(Path(board_or_path))
    )
    eff_intent = _resolve_file_intent(board_or_path, intent, intent_path)

    scan_cfg, geom_hash, cache_key = _gnd_scan_cache_key(
        board, config, eff_intent, pinout, discretization, _geometry_hash
    )

    def solve() -> dict[str, Any]:
        # The active context reaches the solver directly. Only its complete,
        # successful result enters this cache, never the request's replay log.
        result: GndReturnScanResult = solve_gnd_return_noise_scan(
            board, scan_cfg, intent=eff_intent, pinout=pinout, discretization=discretization,
            port_cache=port_cache,
        )
        check_solver_cancelled()
        field = result.to_dict()
        field.pop("board_name", None)
        return field

    payload, source = _GND_RETURN_SCAN_CACHE.get_or_compute(
        cache_key,
        geom_hash,
        solve,
        force_refresh=force_refresh,
        cache_dir=cache_dir,
        ttl_seconds=ttl_seconds,
    )
    if source != "computed" and tracker is not None:
        tracker.skip_stage("mesh_ports", "已复用地回流扫描结果")
        tracker.skip_stage("freq_batch", "已复用地回流扫描结果")
        tracker.start_stage("gnd_scan_full")

    payload = _seal_gnd_scan(board, payload, geom_hash, surface, source)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(payload, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        payload["out_json"] = normalize_path_str(out_json)
    return payload


__all__ = [
    "BoardAnalysisBundle",
    "BoardGeometryCache",
    "RailScanItem",
    "RailScanReport",
    "RecheckResult",
    "WhatIfResult",
    "analyze_board",
    "apply_patches_transactionally",
    "build_before_after_comparison",
    "build_html_report_data",
    "bundle_to_compact_dict",
    "clear_gnd_scan_cache",
    "comparison_to_dict",
    "compute_geometry_hash",
    "generate_patches_for_bundle",
    "get_board_cache",
    "get_cached_gnd_noise_scan",
    "identify_board_gnd_noise",
    "inject_virtual_vias",
    "inspect_rail_roles",
    "intent_from_dict",
    "intent_to_dict",
    "invalidate_board_cache",
    "load_board_cached",
    "load_or_draft_intent",
    "render_comparison_html",
    "resolve_epcb2_file",
    "resolve_rail_inputs",
    "run_analyze",
    "run_bench",
    "run_board_analysis",
    "run_board_diff",
    "run_doctor",
    "run_draft_intent",
    "run_gnd_noise_scan",
    "run_impedance_scan",
    "run_patch",
    "run_recheck",
    "run_report",
    "run_validate",
    "run_what_if",
    "save_intent",
    "scan_all_rails",
    "solver_cache_inputs",
    "layout_cache_inputs",
]
def _stitch_metrics(board, surface, event, started, steps=()):
    from time import perf_counter

    from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
    from eprjphys.patching.stitch_planner import STEPS

    fields = dict(
        layers_bucket=bucket_count(len(board.copper_layers())),
        vias_bucket=bucket_count(len(board.vias)),
        steps_mask=sum(1 << i for i, s in enumerate(STEPS) if s in steps),
    )
    get_telemetry_tracker().track(
        event,
        surface=surface,
        status="ok",
        properties=fields,
        duration_ms=(perf_counter() - started) * 1000,
    )
    return fields


def _stitch_outputs(board_or_path, out_json, out_html=None):
    paths = [Path(p).resolve() for p in (out_json, out_html) if p]
    if len(set(paths)) != len(paths) or (
        not isinstance(board_or_path, BoardGeometry) and Path(board_or_path).resolve() in paths
    ):
        raise ValueError("Output files must be distinct from the input and each other")


def _stitch_payload(result, surface, out_json, pretty):
    payload = _seal_pipeline_dict(result, surface)
    if out_json:
        path = Path(out_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dumps_canonical(payload, pretty=pretty) + "\n", encoding="utf-8")
    return payload


def run_signal_coverage(
    board_or_path,
    *,
    scope="all_non_ground",
    ground_nets=None,
    nets=None,
    pixel_mm=0.1,
    ground_mm=3.0,
    power_mm=10.0,
    target_distance_mm=1.5,
    f_max_mhz=None,
    rise_time_ns=None,
    include_fields=False,
    store_map=None,
    coverage_scope="all",
    out_html=None,
    out_json=None,
    pretty=False,
    surface="cli",
):
    """Audit physical layer contacts and separate unreachable from repairable copper."""
    from time import perf_counter

    from eprjphys.report.html_report import encode_stitch_maps, render_stitch_report
    from eprjphys.solvers.stitch_coverage import (
        CopperScene,
        ReturnAudit,
        ground_radius_mm,
        iter_pour_batches,
        measure_board_return_vias,
    )

    _stitch_outputs(board_or_path, out_json, out_html)
    started = perf_counter()
    board = _ensure_board(board_or_path)
    stitch_advance("init", "读取铺铜和过孔")
    scene = CopperScene(board, pixel_mm, ground_nets)
    stitch_complete("init")
    if coverage_scope not in ("all", "return", "pour"):
        raise ValueError("Unknown coverage scope")
    include_maps = include_fields or bool(out_html)
    audit = ReturnAudit(scene, [], {}, target_distance_mm)
    if coverage_scope != "pour":
        stitch_advance("vias", "计算参考层距离")
        audit = measure_board_return_vias(
            board,
            scene=scene,
            scope=scope,
            nets=nets,
            target_distance_mm=target_distance_mm,
            include_fields=include_maps,
        )
        stitch_complete("vias")
    radius = ground_radius_mm(board, f_max_mhz, rise_time_ns, ground_mm=ground_mm)
    px = scene.grid.pixel_mm
    selected = [n for n in scene.multilayer if nets is None or n in nets]
    store = None if out_html else store_map
    maps = encode_stitch_maps(audit, [], store=store) if include_maps else []
    audit.fields.clear()
    entries = []
    if coverage_scope != "return":
        for batch in iter_pour_batches(scene, selected, ground_mm=radius, power_mm=power_mm):
            encoded = encode_stitch_maps(audit, batch, store=store) if include_maps else []
            for index, f in enumerate(batch):
                area = float(np.count_nonzero(f.fill_mask)) * px**2
                uncovered = f.uncovered_mm2
                blocked = f.unstitchable_mm2
                fixable = area - blocked
                layer = dict(
                    net=f.net,
                    layer=f.layer,
                    target_mm=f.target_mm,
                    copper_mm2=round(area, 6),
                    uncovered_mm2=round(uncovered, 6),
                    unstitchable_mm2=round(blocked, 6),
                    coverage_ratio=round(1 - uncovered / fixable, 6) if fixable > 1e-9 else None,
                )
                entries.append((layer, uncovered, blocked, encoded[index] if encoded else None))
        stitch_complete("pours")
    entries.sort(key=lambda item: (-item[0]["uncovered_mm2"], item[0]["net"], item[0]["layer"]))
    stitch_advance("finish", "整理过孔和图层")
    rows = []
    for t in audit.targets:
        v = t.via
        ends = [
            dict(
                layer=e.layer,
                ref_layer=e.ref_layer,
                ground_net=e.ground_net,
                distance_mm=quantize_float(e.distance_mm, 4),
                served=e.served,
                status="OUTSIDE_GROUND"
                if not e.ref_layer
                else "UNREACHABLE"
                if not math.isfinite(e.distance_mm)
                else "SERVED"
                if e.served
                else "TOO_FAR",
            )
            for e in t.ends
        ]
        rows.append(
            dict(
                net=v.net,
                x_mm=round(v.x_mm, 6),
                y_mm=round(v.y_mm, 6),
                is_tht_pad=v.is_tht_pad,
                connected_layers=list(t.connected_layers),
                exempt=t.exempt,
                served=t.served,
                ends=ends,
                distance_mm=None if t.exempt else quantize_float(t.distance_mm, 4),
            )
        )
    result = dict(
        ok=True,
        board=board.name,
        scope=scope,
        coverage_scope=coverage_scope,
        ground_nets=sorted(scene.grounds),
        warnings=scene.warnings,
        ground_mm=radius,
        power_mm=power_mm,
        pixel_mm=px,
        target_distance_mm=target_distance_mm,
        targets=rows,
        unserved_indices=[
            i for i, row in enumerate(rows) if not row["exempt"] and not row["served"]
        ],
        served_count=len(rows) - audit.exempt_count - len(audit.unserved),
        exempt_count=audit.exempt_count,
        unserved_count=len(audit.unserved),
        layers=[item[0] for item in entries],
        uncovered_mm2=round(sum(item[1] for item in entries), 6),
        unstitchable_mm2=round(sum(item[2] for item in entries), 6),
    )
    if include_fields or out_html:
        result["maps"] = maps + [item[3] for item in entries]
        result["holes"] = [[v.net, v.x_mm, v.y_mm, v.pad_mm] for v in scene.holes]
        if out_html:
            path = Path(out_html)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render_stitch_report(result), encoding="utf-8")
            result["out_html"] = str(path)
        if not include_fields:
            result.pop("maps")
            result.pop("holes")
    _stitch_metrics(board, "solver", "solver.stitch_coverage", started)
    return _stitch_payload(result, surface, out_json, pretty)


def build_recommended_rules(
    board: BoardGeometry,
    *,
    target_net: str | None = None,
    current_a: float | None = None,
    max_drop_mv: float | None = None,
    patches: Sequence[Any] = (),
) -> dict[str, Any]:
    """Build structured pre-routing / DRC rule recommendations for external MCP/EDA tools."""
    from eprjphys.core.units import MIL_TO_MM
    from eprjphys.patching.stitch_planner import resolve_stitch_rules

    mm_to_mil = 1.0 / MIL_TO_MM

    sizes, eff_clearance, eff_hole_clearance, effective_rules = resolve_stitch_rules(board)
    board_defaults: dict[str, Any] = (
        board.design_rules.to_compact_dict()
        if getattr(board, "design_rules", None) is not None
        else {"source": "default"}
    )
    board_defaults.setdefault("min_clearance_mm", round(eff_clearance, 4))
    if eff_hole_clearance > 0.0:
        board_defaults.setdefault("hole_clearance_mm", round(eff_hole_clearance, 4))
    if sizes:
        board_defaults.setdefault("default_via_pad_mm", sizes[0][0])
        board_defaults.setdefault("default_via_drill_mm", sizes[0][1])

    net_rules: list[dict[str, Any]] = []
    if target_net:
        traces = board.traces_on_net(target_net)
        cur_min_w = min((t.width_mm for t in traces if t.width_mm > 0), default=None)
        widen_targets = [
            float(p.params["target_width_mm"])
            for p in patches
            if getattr(p, "kind", None) in LINE_KINDS
            and isinstance(getattr(p, "params", None), dict)
            and p.params.get("target_width_mm") is not None
        ]
        rec_w = 0.508
        if current_a is not None and current_a > 0:
            rec_w = max(rec_w, round(0.4 * float(current_a), 3))
        if widen_targets:
            rec_w = max(rec_w, max(widen_targets))
        if board.design_rules and board.design_rules.min_trace_width_mm:
            rec_w = max(rec_w, float(board.design_rules.min_trace_width_mm))
        rec_w = round(min(rec_w, 5.0), 4)
        entry: dict[str, Any] = {
            "net": target_net,
            "recommended_min_width_mm": rec_w,
            "recommended_min_width_mil": round(rec_w * mm_to_mil, 2),
        }
        if cur_min_w is not None:
            entry["current_min_width_mm"] = round(cur_min_w, 4)
            entry["current_min_width_mil"] = round(cur_min_w * mm_to_mil, 2)
        if current_a is not None:
            entry["operating_current_a"] = round(float(current_a), 4)
        if max_drop_mv is not None:
            entry["measured_max_drop_mv"] = round(float(max_drop_mv), 3)
        net_rules.append(entry)

    return {
        "board_defaults": board_defaults,
        "stitch_rules": effective_rules,
        "net_rules": net_rules,
    }


def run_remedy_stitch(
    board_or_path,
    *,
    steps=("pad", "power", "return", "ground"),
    with_physics=False,
    power_scope="all",
    use_hotspots=False,
    capture_preview=None,
    review_preview=None,
    apply=False,
    adapter=None,
    intent=None,
    intent_path=None,
    out_json=None,
    out_html=None,
    pretty=False,
    surface="cli",
    **options,
):
    """Cascade virtual changes. Native edits are restricted to explicit LC EDA writes."""
    from time import perf_counter

    from eprjphys.core.net_classification import is_power_or_supply_net
    from eprjphys.patching.stitch_physics import (
        PowerBaseline,
        StitchPreview,
        compare_mounting,
        compare_returns,
    )
    from eprjphys.patching.stitch_planner import (
        StitchPlan,
        append_stitch_batch,
        plan_four_step_stitch,
    )
    from eprjphys.solvers.stitch_coverage import CopperScene, ground_radius_mm
    from eprjphys.solvers.worker_runner import SolverWorkerError

    started = perf_counter()
    _stitch_outputs(board_or_path, out_json, out_html)
    board = _ensure_board(board_or_path)
    if intent_path:
        intent = load_power_intent(Path(intent_path))
    stitch_advance("init", "读取铺铜和过孔")
    if review_preview is not None:
        if apply or not with_physics:
            raise ValueError("Review is read-only")
        grounds = review_preview.grounds
        power_nets = review_preview.power_nets
        batches = review_preview.batches
        plan = StitchPlan(board=board)
        for step, patches in batches:
            before = plan.board
            plan.board = append_stitch_batch(before, patches)
            plan.stages[step] = (before, plan.board, patches)
    else:
        scene = CopperScene(board, options.get("pixel_mm", 0.1), options.get("ground_nets"))
        grounds = scene.grounds
        if power_scope not in ("all", "power"):
            raise ValueError("Unknown power scope")
        named = options.get("nets")
        power_nets = [
            n
            for n in scene.multilayer
            if n not in grounds
            and (
                n in named
                if named is not None
                else (
                    power_scope == "all"
                    or is_power_or_supply_net(n)
                    or (board.nets.get(n) and board.nets[n].is_power)
                    or (intent and intent.get_rail(n))
                )
            )
        ]
    stitch_complete("init")
    physics = {}
    loads = {}

    def solve_power(power_board):
        errors = {}
        for index, net in enumerate(power_nets):
            stitch_advance(
                "loads", f"{net} · 基线 {index + 1}/{len(power_nets)}", index, len(power_nets)
            )
            try:
                case = run_board_analysis(
                    power_board, net=net, intent=intent, skip_return_path=True, top_n=50
                )
                if case.ir_result.skipped_sinks:
                    errors[net] = "disconnected_sinks"
                else:
                    loads[net] = PowerBaseline.from_case(case)
                del case
            except SolverWorkerError:
                raise
            except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
                errors[net] = str(exc)
        stitch_complete("loads")
        physics["power_unavailable"] = errors
        return loads, loads

    if review_preview is None:
        plan = plan_four_step_stitch(
            board,
            scene=scene,
            steps=steps,
            power_nets=power_nets,
            before_power=(lambda stage: solve_power(stage.board))
            if with_physics or use_hotspots
            else None,
            **options,
        )
        if capture_preview:
            capture_preview(
                StitchPreview(
                    grounds,
                    power_nets,
                    tuple((k, stage[2]) for k, stage in plan.stages.items()),
                    loads,
                    physics.get("power_unavailable"),
                    deepcopy(intent) if loads else None,
                )
            )
    elif "power" in plan.stages:
        if review_preview.baselines and review_preview.intent == intent:
            loads = review_preview.baselines
            physics["power_unavailable"] = dict(review_preview.errors or {})
            stitch_complete("loads")
        else:
            solve_power(plan.stages["power"][0])
    counts = {k: len(stage[2]) for k, stage in plan.stages.items()}
    if with_physics:
        stitch_advance("physics", "检查去耦电容安装电感")
        if "pad" in counts:
            physics.update(compare_mounting(*plan.stages["pad"], grounds))
        if "power" in counts:
            physics["power"] = []
            for index, (net, old) in enumerate(loads.items()):
                stitch_advance(
                    "physics",
                    f"{net} · 改后 {index + 1}/{len(loads)}",
                    index,
                    len(loads),
                    fraction=(index + 1) / (len(loads) + 2),
                )
                try:
                    new = run_board_analysis(
                        plan.stages["power"][1],
                        net=net,
                        intent=intent,
                        **old.inputs,
                        skip_return_path=True,
                    )
                    if new.ir_result.skipped_sinks:
                        raise ValueError("disconnected_sinks")
                    a, b = old.drop_mv, new.ir_result.max_ir_drop_v * 1e3
                    u, w = old.utilization, new.via_report.max_utilization
                    physics["power"].append(
                        dict(
                            net=net,
                            current_a=old.inputs["current_a"],
                            before_drop_mv=a,
                            after_drop_mv=b,
                            delta_v_drop_mv=a - b,
                            before_utilization=u,
                            after_utilization=w,
                            delta_utilization=u - w,
                        )
                    )
                except SolverWorkerError:
                    raise
                except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
                    physics["power_unavailable"][net] = str(exc)
        if "return" in counts:
            stitch_advance("physics", "计算换层回路电感和转移阻抗", fraction=0.92)
            before, _, patches = plan.stages["return"]
            physics["return_ports"] = compare_returns(before, patches)
        physics["basis"] = "virtual_plan"
        physics["load_source"] = "intent" if intent else "auto_draft"
        stitch_complete("physics")
    stitch_advance("finish", "整理候选孔和阻塞点")
    if review_preview is not None:
        return _stitch_payload(
            dict(ok=True, dry_run=True, physics=physics), surface, out_json, pretty
        )
    result = dict(
        ok=True,
        board=board.name,
        dry_run=not apply,
        steps=counts,
        warnings=scene.warnings,
        power_nets=power_nets if "power" in counts else [],
        power_scope="selected" if options.get("nets") is not None else power_scope,
        hotspots=bool((with_physics or use_hotspots) and "power" in counts),
        effective_rules=plan.effective_rules,
        patch_count=len(plan.patches),
        patches=[dataclasses.asdict(p) for p in plan.patches],
        blocked=[dataclasses.asdict(s) for s in plan.blocked],
        ground_mm=ground_radius_mm(
            board,
            options.get("f_max_mhz"),
            options.get("rise_time_ns"),
            ground_mm=options.get("ground_mm", 3.0),
        ),
    )
    if with_physics:
        result["physics"] = physics
    if out_html:
        from eprjphys.report.html_report import render_stitch_report

        # Preserve the original fields as the background. This is always a
        # preview, even if a later native DRC round prunes some candidates.
        scan = run_signal_coverage(board, include_fields=True, surface=surface, **options)
        projected = run_signal_coverage(plan.board, surface=surface, **options)
        preview = {
            **result,
            "projected": {
                k: projected[k] for k in ("unserved_count", "uncovered_mm2", "unstitchable_mm2")
            },
        }
        path = Path(out_html)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_stitch_report(scan, preview=preview), encoding="utf-8")
        result["out_html"] = str(path)
    if apply:
        if not board.source_eda.lower().startswith(("jlc", "lceda")):
            raise ValueError("Native stitching requires an LC EDA board")
        if adapter is None:
            from eprjphys.adapters.lceda_cli import LcedaCliClient

            if isinstance(board_or_path, BoardGeometry):
                raise ValueError("Native writes require the source project")
            source = Path(board_or_path).resolve()
            root = source if source.is_dir() else source.parent
            if source.is_file() and source.suffix.lower() == ".epcb2":
                target = source
                if root.name.lower() == "pcb":
                    root = root.parent
            elif source.is_dir() or source.suffix.lower() == ".eprj3":
                targets = sorted(root.rglob("*.epcb2"))
                if len(targets) != 1:
                    raise ValueError("Select one .epcb2 when applying in a multi-board project")
                target = targets[0]
            else:
                target = source
            if target.suffix.lower() == ".epcb2" and (
                source.is_dir() or source.suffix.lower() != ".eprj3"
            ):
                indexes = sorted(root.glob("*.eprj3"))
                if len(indexes) == 1:
                    source = indexes[0]
            if target.suffix.lower() not in (".epcb2", ".epro2", ".eprj3") or not target.is_file():
                raise ValueError("Expected an LC EDA PCB or project file")
            native = LcedaCliAdapter(
                client=LcedaCliClient(timeout_s=150),
                project_path=source,
                epcb2_path=target,
                layer_id_to_name=board.layer_id_to_name,
            )
        else:
            native = adapter
        try:
            transaction = native.apply_batch_patches_with_prune(plan.patches)
        finally:
            if adapter is None:
                native.close()
            if not isinstance(board_or_path, BoardGeometry):
                invalidate_board_cache(board_or_path)
        result.update(
            transaction=transaction,
            applied=transaction["status"] == "applied",
            ok=transaction["status"] in ("applied", "no_changes"),
        )
    result["steps_mask"] = _stitch_metrics(board, "solver", "solver.stitch_plan", started, counts)[
        "steps_mask"
    ]
    return _stitch_payload(result, surface, out_json, pretty)
