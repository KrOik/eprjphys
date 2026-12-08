"""Zero-dependency local CORS/PNA HTTP bridge for JLC EDA Pro 4.1+ extensions.

Binds by default to `127.0.0.1:49620` using Python stdlib `ThreadingHTTPServer`,
caches parsed `BoardGeometry` instances by SHA-256 `board_token` (plus canonical
`geometry_hash` independent of ZIP timestamps), caches per-board return-path scans
and solver analysis results across memory LRU + optional atomic JSON disk cache,
and exposes `/health`, `/api/v1/inspect`, `/api/v1/analyze`, and `/api/v1/cache/clear`.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import importlib.util
import json
import math
import os
import tempfile
import threading
import time
import weakref
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_A,
    PREC_GRID,
    PREC_J,
    PREC_MIL,
    PREC_MM,
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    dumps_canonical,
    quantize_float,
    quantize_grid,
)
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.models import PatchKind
from eprjphys.report.summary import (
    SEVERITY_RANK,
    build_overall_assessment,
    describe_downgraded,
    describe_hotspot,
    describe_patch,
    describe_return_path,
    describe_via,
    grade_temperature,
    layer_display_name,
    make_finding_id,
    translate_bridge_error,
)
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, solve_dc_ir_from_board
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import check_via_currents

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 49620
MAX_BODY_BYTES: int = 100 * 1024 * 1024  # 100 MiB
ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".epro2", ".epcb2", ".epru"})
MM_TO_MIL: float = 1.0 / MIL_TO_MM  # 39.37007874015748
DEFAULT_ZOOM_HALF_SPAN_MIL: float = 120.0
MAX_HEATMAP_DIM: int = 128

MIN_DX_MM: float = 0.05
MAX_DX_MM: float = 5.0
MIN_TOP_N: int = 1
MAX_TOP_N: int = 200
MAX_VOLTAGE_V: float = 1000.0
MAX_CURRENT_A: float = 1000.0
MIN_AMBIENT_TEMP_C: float = -50.0
MAX_AMBIENT_TEMP_C: float = 200.0
CACHE_ITEM_CAP: int = 200
CACHE_SCHEMA_VERSION: str = f"{__version__}:bridge_v2"
MAX_CONCURRENT_SOLVES: int = 2

_NATIVE_VIA_PATCH_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
    }
)


class BoardTokenNotFoundError(KeyError):
    """Raised when an unknown or LRU-evicted board_token is requested."""


class BridgeValidationError(ValueError):
    """Client input validation error with optional friendly Chinese metadata."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_PARAM",
        user_title: str | None = None,
        user_message: str | None = None,
        hints: list[str] | None = None,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.user_title = user_title
        self.user_message = user_message
        self.hints = hints
        self.recoverable = recoverable


class _KeyLock:
    """Weak-referenceable lock wrapper for per-cache-key single-flight deduplication."""

    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.Lock()


@dataclass(slots=True)
class CachedBoardEntry:
    board_token: str
    filename: str
    board: BoardGeometry
    intent: PowerIntent
    geometry_hash: str = ""


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _round_pt(pt: tuple[float, float]) -> list[float]:
    return [_q0(pt[0], 5), _q0(pt[1], 5)]


def compute_geometry_hash(board: BoardGeometry) -> str:
    """Compute a deterministic SHA-256 hash of solver-relevant `BoardGeometry`.

    Independent of ZIP timestamps, export metadata, or upload filename so
    re-reading an unchanged PCB from EasyEDA Pro hits the solver cache.
    """
    stackup = [
        [
            layer.name,
            int(layer.index),
            layer.kind,
            round(float(layer.thickness_m), 9),
            layer.material,
        ]
        for layer in sorted(board.stackup, key=lambda item: (item.index, item.name))
    ]
    nets = [
        [name, bool(info.is_power), bool(info.is_ground), bool(info.is_high_speed)]
        for name, info in sorted(board.nets.items())
    ]
    polygons = sorted(
        [
            p.layer,
            p.net,
            [_round_pt(pt) for pt in p.exterior_mm],
            sorted([_round_pt(pt) for pt in hole] for hole in p.holes_mm),
        ]
        for p in board.polygons
    )
    traces = sorted(
        [
            t.layer,
            t.net,
            min(_round_pt(t.start_mm), _round_pt(t.end_mm)),
            max(_round_pt(t.start_mm), _round_pt(t.end_mm)),
            round(float(t.width_mm), 5),
        ]
        for t in board.traces
    )
    vias = sorted(
        [
            v.net,
            round(float(v.x_mm), 5),
            round(float(v.y_mm), 5),
            round(float(v.drill_mm), 5),
            round(float(v.pad_mm), 5),
            v.start_layer,
            v.end_layer,
            round(float(v.plating_m), 9),
            bool(v.is_tht_pad),
        ]
        for v in board.vias
    )
    pads = sorted(
        [
            p.refdes,
            p.pin,
            p.net,
            p.layer,
            round(float(p.x_mm), 5),
            round(float(p.y_mm), 5),
            round(float(p.width_mm), 5),
            round(float(p.height_mm), 5),
            round(float(p.drill_mm), 5),
            bool(p.plated),
        ]
        for p in board.pads
    )
    keepouts = sorted(
        [
            k.layer,
            k.reason,
            sorted(k.prohibit_types),
            [_round_pt(pt) for pt in k.exterior_mm],
        ]
        for k in board.keepouts
    )
    outline = (
        {
            "exterior": [_round_pt(pt) for pt in board.outline.exterior_mm],
            "cutouts": sorted([_round_pt(pt) for pt in c] for c in board.outline.cutouts_mm),
        }
        if board.outline is not None
        else None
    )

    canonical = {
        "stackup": stackup,
        "nets": nets,
        "polygons": polygons,
        "traces": traces,
        "vias": vias,
        "pads": pads,
        "keepouts": keepouts,
        "outline": outline,
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


class BoardCache:
    """Thread-safe in-memory LRU cache of parsed boards keyed by SHA-256 token."""

    def __init__(self, max_entries: int = 8) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, CachedBoardEntry] = OrderedDict()

    def get(self, token: str) -> CachedBoardEntry | None:
        with self._lock:
            entry = self._entries.get(token)
            if entry is not None:
                self._entries.move_to_end(token)
            return entry

    def put(self, entry: CachedBoardEntry) -> None:
        with self._lock:
            self._entries[entry.board_token] = entry
            self._entries.move_to_end(entry.board_token)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(
        self,
        *,
        board_token: str | None = None,
        geometry_hash: str | None = None,
    ) -> int:
        with self._lock:
            if board_token is None and geometry_hash is None:
                count = len(self._entries)
                self._entries.clear()
                return count
            removed = 0
            for tok in list(self._entries.keys()):
                entry = self._entries[tok]
                if (board_token is not None and tok == board_token) or (
                    geometry_hash is not None and entry.geometry_hash == geometry_hash
                ):
                    del self._entries[tok]
                    removed += 1
            return removed

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class _ReturnPathCache:
    """Thread-safe LRU cache of board-wide return-path reports keyed by `geometry_hash`."""

    def __init__(self, max_entries: int = 16) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, BoardReturnPathReport] = OrderedDict()

    def get(self, geometry_hash: str) -> BoardReturnPathReport | None:
        with self._lock:
            rep = self._entries.get(geometry_hash)
            if rep is not None:
                self._entries.move_to_end(geometry_hash)
            return rep

    def put(self, geometry_hash: str, report: BoardReturnPathReport) -> None:
        with self._lock:
            self._entries[geometry_hash] = report
            self._entries.move_to_end(geometry_hash)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self, geometry_hash: str | None = None) -> int:
        with self._lock:
            if geometry_hash is None:
                count = len(self._entries)
                self._entries.clear()
                return count
            return 1 if self._entries.pop(geometry_hash, None) is not None else 0


class AnalysisCache:
    """Thread-safe two-tier (memory LRU + optional atomic JSON disk) solver result cache."""

    def __init__(
        self,
        *,
        max_entries: int = 32,
        cache_dir: Path | str | None = None,
        max_disk_entries: int = 64,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._max_disk_entries = max(1, int(max_disk_entries))
        self._cache_dir: Path | None = Path(cache_dir) if cache_dir is not None else None
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._hits: int = 0
        self._misses: int = 0
        self._memory_hits: int = 0
        self._disk_hits: int = 0

        if self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._cache_dir = None

    @staticmethod
    def _is_safe_key(cache_key: str) -> bool:
        return bool(cache_key) and all(ch in "0123456789abcdef" for ch in cache_key)

    def _disk_path(self, cache_key: str) -> Path | None:
        if self._cache_dir is None or not self._is_safe_key(cache_key):
            return None
        return self._cache_dir / f"{cache_key}.json"

    def _prune_disk_locked(self) -> None:
        if self._cache_dir is None:
            return
        try:
            files = sorted(
                self._cache_dir.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
            )
            excess = len(files) - self._max_disk_entries
            for old_file in files[: max(0, excess)]:
                old_file.unlink(missing_ok=True)
        except OSError:
            pass

    def get(
        self, cache_key: str, *, record_miss: bool = True
    ) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is not None:
                self._entries.move_to_end(cache_key)
                self._hits += 1
                self._memory_hits += 1
                return entry, "memory"

            disk_path = self._disk_path(cache_key)
            if disk_path is not None and disk_path.is_file():
                try:
                    loaded = json.loads(disk_path.read_text(encoding="utf-8"))
                    if (
                        isinstance(loaded, dict)
                        and loaded.get("schema_version") == CACHE_SCHEMA_VERSION
                        and loaded.get("cache_key") == cache_key
                        and isinstance(loaded.get("payload"), dict)
                    ):
                        self._entries[cache_key] = loaded
                        self._entries.move_to_end(cache_key)
                        while len(self._entries) > self._max_entries:
                            self._entries.popitem(last=False)
                        self._hits += 1
                        self._disk_hits += 1
                        return loaded, "disk"
                except (OSError, ValueError, TypeError):
                    with contextlib.suppress(OSError):
                        disk_path.unlink(missing_ok=True)

            if record_miss:
                self._misses += 1
            return None, "computed"

    def put(self, cache_key: str, entry: dict[str, Any]) -> None:
        with self._lock:
            self._entries[cache_key] = entry
            self._entries.move_to_end(cache_key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

            disk_path = self._disk_path(cache_key)
            if disk_path is not None:
                tmp_path = disk_path.with_suffix(
                    f".tmp.{os.getpid()}.{threading.get_ident()}"
                )
                try:
                    data = dumps_canonical(entry)
                    tmp_path.write_text(data, encoding="utf-8", newline="\n")
                    os.replace(tmp_path, disk_path)
                    self._prune_disk_locked()
                except (OSError, ValueError, TypeError):
                    with contextlib.suppress(OSError):
                        tmp_path.unlink(missing_ok=True)

    def clear(
        self,
        *,
        geometry_hash: str | None = None,
        board_token: str | None = None,
    ) -> int:
        cleared_keys: set[str] = set()
        with self._lock:
            if geometry_hash is None and board_token is None:
                cleared_keys.update(self._entries.keys())
                self._entries.clear()
                if self._cache_dir is not None:
                    try:
                        for fp in self._cache_dir.glob("*.json"):
                            cleared_keys.add(fp.stem)
                            fp.unlink(missing_ok=True)
                    except OSError:
                        pass
                return len(cleared_keys)

            for key in list(self._entries.keys()):
                item = self._entries[key]
                if (geometry_hash is not None and item.get("geometry_hash") == geometry_hash) or (
                    board_token is not None and item.get("board_token") == board_token
                ):
                    del self._entries[key]
                    cleared_keys.add(key)

            if self._cache_dir is not None:
                try:
                    for fp in self._cache_dir.glob("*.json"):
                        try:
                            item = json.loads(fp.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            continue
                        if not isinstance(item, dict):
                            continue
                        if (
                            geometry_hash is not None
                            and item.get("geometry_hash") == geometry_hash
                        ) or (board_token is not None and item.get("board_token") == board_token):
                            fp.unlink(missing_ok=True)
                            cleared_keys.add(fp.stem)
                except OSError:
                    pass
        return len(cleared_keys)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "memory_hits": self._memory_hits,
                "disk_hits": self._disk_hits,
                "entries": len(self._entries),
                "disk_enabled": self._cache_dir is not None,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _default_disk_cache_dir() -> Path:
    candidate = Path.home() / ".cache" / "eprjphys" / "bridge_cache"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        return Path(tempfile.gettempdir()) / "eprjphys_bridge_cache"


def _mm_to_mil(val_mm: float) -> float:
    return _q0(float(val_mm) * MM_TO_MIL, PREC_MIL)


def _zoom_box_mil(
    x_mm: float,
    y_mm: float,
    half_span_mil: float = DEFAULT_ZOOM_HALF_SPAN_MIL,
) -> list[float]:
    """Return `[left, right, top, bottom]` in mils around `(x_mm, y_mm)`."""
    xm = float(x_mm) * MM_TO_MIL
    ym = float(y_mm) * MM_TO_MIL
    return [
        _q0(xm - half_span_mil, PREC_MIL),
        _q0(xm + half_span_mil, PREC_MIL),
        _q0(ym + half_span_mil, PREC_MIL),
        _q0(ym - half_span_mil, PREC_MIL),
    ]


def _parse_finite_float(
    raw: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    exclusive_min: bool = False,
) -> float:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be a finite number.")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be a valid number.") from exc
    if not math.isfinite(val):
        raise BridgeValidationError(f"Parameter '{name}' must be finite (not NaN/Infinity).")
    if min_val is not None:
        if exclusive_min and val <= min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be > {min_val}.")
        if not exclusive_min and val < min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be >= {min_val}.")
    if max_val is not None and val > max_val:
        raise BridgeValidationError(f"Parameter '{name}' must be <= {max_val}.")
    return val


def _parse_bounded_int(raw: Any, name: str, *, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    if isinstance(raw, float) and (not math.isfinite(raw) or not raw.is_integer()):
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.") from exc
    if val < min_val or val > max_val:
        raise BridgeValidationError(
            f"Parameter '{name}' must be between {min_val} and {max_val}."
        )
    return val


def _sanitize_upload_filename(raw_name: Any) -> str:
    """Strip path components and enforce allowed JLC EDA file extensions."""
    if raw_name is not None and not isinstance(raw_name, str):
        raise BridgeValidationError(
            "Uploaded filename must be a string.",
            error_code="INVALID_FILE",
        )
    candidate = (raw_name or "").strip().replace("\\", "/")
    basename = Path(candidate).name if candidate else "board.epro2"
    if basename in {"", ".", ".."}:
        raise BridgeValidationError("Uploaded filename is invalid.", error_code="INVALID_FILE")
    suffix = Path(basename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise BridgeValidationError(
            f"Unsupported file extension '{suffix or '<none>'}'; expected {allowed}.",
            error_code="INVALID_FILE",
        )
    # Allow only safe ASCII/word/dot/dash/space characters inside temp directory.
    safe_stem = "".join(
        ch if (ch.isalnum() or ch in "._- ") else "_" for ch in Path(basename).stem
    )
    safe_stem = safe_stem.strip() or "board"
    return f"{safe_stem}{suffix}"


def _solver_stack_status() -> dict[str, bool]:
    pkgs = ("numpy", "scipy", "shapely", "yaml", "pyamg", "skfem", "scikit_fem", "pyclipper")
    found = {name: importlib.util.find_spec(name) is not None for name in pkgs}
    return {
        "numpy": found["numpy"],
        "scipy": found["scipy"],
        "shapely": found["shapely"],
        "pyyaml": found["yaml"],
        "pyamg": found["pyamg"],
        "scikit_fem": found["skfem"] or found["scikit_fem"],
        "pyclipper": found["pyclipper"],
    }


def _board_bbox_list(board: BoardGeometry) -> list[float]:
    bbox = board.bounding_box_mm()
    if bbox is None:
        return [0.0, 0.0, 0.0, 0.0]
    return [_q0(v, PREC_MM) for v in bbox]


def _unanalysable_reason(has_copper: bool, unique_ref_count: int) -> str | None:
    if not has_copper:
        return "该网络暂无有效走线或覆铜"
    if unique_ref_count < 2:
        return "元件不足，无法形成回路（至少需要 2 个不同器件焊盘）"
    return None


def _build_rails_payload(
    board: BoardGeometry,
    intent: PowerIntent,
) -> tuple[list[dict[str, Any]], str | None]:
    """Build rail choices with `analyzable`, default flags, and best default rail net."""
    from eprjphys.cli.main import _pick_default_rail

    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    rails_out: list[dict[str, Any]] = []
    seen_nets: set[str] = set()

    for rail in sorted(intent.rails, key=lambda item: item.net):
        seen_nets.add(rail.net)
        net_pads = board.pads_on_net(rail.net)
        pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
        has_copper = rail.net in copper_nets
        analyzable = has_copper and (len(pad_refs) >= 2)
        src_refs = (
            [r for r in rail.source_refs if r in pad_refs]
            or (pad_refs[:1] if pad_refs else [])
        )
        load_refs = [r for r in rail.load_refs if r in pad_refs and r not in src_refs]
        if not load_refs:
            load_refs = [r for r in pad_refs if r not in src_refs]
        if not load_refs and len(src_refs) >= 2:
            load_refs = src_refs[1:]
            src_refs = src_refs[:1]
        v_is_default = rail.nominal_voltage_v is None
        i_is_default = rail.max_current_a is None
        rails_out.append(
            {
                "net": rail.net,
                "source_refs": sorted(dict.fromkeys(src_refs)),
                "load_refs": sorted(dict.fromkeys(load_refs)),
                "nominal_voltage_v": (
                    _q0(rail.nominal_voltage_v, PREC_V) if not v_is_default else 3.3
                ),
                "max_current_a": (
                    _q0(rail.max_current_a, PREC_A) if not i_is_default else 1.0
                ),
                "voltage_is_default": v_is_default,
                "current_is_default": i_is_default,
                "pad_count": len(net_pads),
                "analyzable": analyzable,
                "unanalysable_reason": _unanalysable_reason(has_copper, len(pad_refs)),
            }
        )

    # Ensure analyzable copper nets are still selectable even if not named like power rails.
    if not any(item["analyzable"] for item in rails_out):
        for net_name in sorted(copper_nets):
            if net_name in seen_nets:
                continue
            net_pads = board.pads_on_net(net_name)
            pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
            if len(pad_refs) >= 2:
                rails_out.append(
                    {
                        "net": net_name,
                        "source_refs": [pad_refs[0]],
                        "load_refs": pad_refs[1:],
                        "nominal_voltage_v": 3.3,
                        "max_current_a": 1.0,
                        "voltage_is_default": True,
                        "current_is_default": True,
                        "pad_count": len(net_pads),
                        "analyzable": True,
                        "unanalysable_reason": None,
                    }
                )

    default_rail: str | None = None
    try:
        picked_net, *_ = _pick_default_rail(board, intent)
        default_rail = picked_net
    except ValueError:
        first_ok = next((r["net"] for r in rails_out if r["analyzable"]), None)
        default_rail = first_ok or (rails_out[0]["net"] if rails_out else None)

    return rails_out, default_rail


def _downsample_grid_2d(
    grid: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    max_dim: int = MAX_HEATMAP_DIM,
) -> tuple[np.ndarray, float, float, int, int]:
    """Vectorized block-max downsample to `<= max_dim` per axis with exact extent preservation."""
    ny, nx = grid.shape
    sy = max(1, math.ceil(ny / max_dim))
    sx = max(1, math.ceil(nx / max_dim))
    if sy == 1 and sx == 1:
        return grid, float(dx_mm), float(dy_mm), 1, 1

    true_w = float(nx) * float(dx_mm)
    true_h = float(ny) * float(dy_mm)

    if ny % sy == 0 and nx % sx == 0:
        out_ny = ny // sy
        out_nx = nx // sx
        blocks = grid.reshape(out_ny, sy, out_nx, sx).transpose(0, 2, 1, 3)
        blocks_flat = blocks.reshape(out_ny, out_nx, sy * sx)
        finite = np.isfinite(blocks_flat)
        has_valid = np.any(finite, axis=2)
        safe = np.where(finite, blocks_flat, -np.inf)
        out = np.where(has_valid, np.max(safe, axis=2), np.nan)
        return out, float(dx_mm) * sx, float(dy_mm) * sy, sx, sy

    # Non-divisible axes: partition [0, ny) and [0, nx) evenly via floor(linspace)
    # so out_nx * dx_ds == true_w and out_ny * dy_ds == true_h with zero coordinate drift.
    out_ny = min(max_dim, ny) if sy > 1 else ny
    out_nx = min(max_dim, nx) if sx > 1 else nx
    y_starts = np.floor(np.linspace(0, ny, out_ny + 1)).astype(int)[:-1]
    x_starts = np.floor(np.linspace(0, nx, out_nx + 1)).astype(int)[:-1]

    safe = np.where(np.isfinite(grid), grid, -np.inf)
    row_max = np.maximum.reduceat(safe, y_starts, axis=0)
    block_max = np.maximum.reduceat(row_max, x_starts, axis=1)
    out = np.where(np.isfinite(block_max), block_max, np.nan)
    return out, true_w / float(out_nx), true_h / float(out_ny), sx, sy


def _flatten_grid_rounded(grid: np.ndarray) -> list[float | None]:
    result = quantize_grid(grid, decimals=PREC_GRID, flatten=True)
    return result if isinstance(result, list) else []


def _build_heatmaps_payload(
    ir_res: DcIr25DResult,
    coupled_res: CoupledElectroThermal25DResult | None,
    *,
    coupled_requested: bool = False,
) -> list[dict[str, Any]]:
    x0 = float(ir_res.x_coords_mm[0]) - 0.5 * float(ir_res.dx_mm)
    y0 = float(ir_res.y_coords_mm[0]) - 0.5 * float(ir_res.dy_mm)
    thermal_by_layer: dict[str, np.ndarray] = {}
    if coupled_res is not None:
        th = coupled_res.thermal_result
        for idx, lname in enumerate(th.layer_names):
            thermal_by_layer[lname] = th.temperature_c[idx]

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_res.layer_names):
        v_map = ir_res.voltage_v[idx]
        orig_ny, orig_nx = v_map.shape
        true_w = float(orig_nx) * float(ir_res.dx_mm)
        true_h = float(orig_ny) * float(ir_res.dy_mm)
        drop_mv = (ir_res.reference_voltage_v - v_map) * 1.0e3
        j_map = ir_res.current_density_a_per_mm2[idx]

        drop_ds, dx_ds, dy_ds, sx, sy = _downsample_grid_2d(drop_mv, ir_res.dx_mm, ir_res.dy_mm)
        j_ds, _, _, _, _ = _downsample_grid_2d(j_map, ir_res.dx_mm, ir_res.dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        temp_flat: list[float | None] | None = None
        temp_null_reason: str | None = None
        if lname in thermal_by_layer:
            t_ds, _, _, _, _ = _downsample_grid_2d(
                thermal_by_layer[lname], ir_res.dx_mm, ir_res.dy_mm
            )
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)
            else:
                temp_null_reason = (
                    f"温度场网格尺寸 ({t_ds.shape[1]}x{t_ds.shape[0]}) 与压降场 "
                    f"({nx_ds}x{ny_ds}) 不一致，无法叠加显示。"
                )
        elif coupled_requested or coupled_res is not None:
            temp_null_reason = f"该层 ({layer_display_name(lname)}) 未生成稳态温度场数据。"
        else:
            temp_null_reason = "未勾选「同时评估温升」，勾选后重新检查即可查看温度场。"

        heatmaps.append(
            {
                "layer": lname,
                "layer_display": layer_display_name(lname),
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "orig_shape": [int(orig_nx), int(orig_ny)],
                "downsample": [int(sx), int(sy)],
                "origin_mm": [_q0(x0, PREC_MM), _q0(y0, PREC_MM)],
                "extent_mm": [_q0(true_w, 4), _q0(true_h, 4)],
                "dx_mm": _q0(dx_ds, 4),
                "dy_mm": _q0(dy_ds, 4),
                "dx_mm_effective": _q0(ir_res.dx_mm, 4),
                "drop_mv": _flatten_grid_rounded(drop_ds),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                "temp_c": temp_flat,
                "temp_c_null_reason": temp_null_reason,
            }
        )
    return heatmaps


def _inspect_board_bytes(
    cache: BoardCache,
    raw_bytes: bytes,
    raw_filename: Any,
    *,
    force_refresh: bool = False,
    return_path_cache: _ReturnPathCache | None = None,
) -> dict[str, Any]:
    if not raw_bytes:
        raise BridgeValidationError("Uploaded board payload is empty.", error_code="INVALID_FILE")
    safe_name = _sanitize_upload_filename(raw_filename)
    board_token = hashlib.sha256(raw_bytes).hexdigest()

    entry = None if force_refresh else cache.get(board_token)
    cache_hit = entry is not None
    if entry is None:
        with tempfile.TemporaryDirectory(prefix="eprjphys_bridge_") as tmpdir:
            tmp_path = Path(tmpdir) / safe_name
            tmp_path.write_bytes(raw_bytes)
            try:
                board = load_jlc_board(tmp_path)
            except (
                zipfile.BadZipFile,
                KeyError,
                UnicodeDecodeError,
                json.JSONDecodeError,
            ) as exc:
                raise BridgeValidationError(
                    f"Failed to parse uploaded JLC EDA file '{safe_name}': {exc}",
                    error_code="INVALID_FILE",
                ) from exc
        intent = draft_power_intent_from_board(board)
        geometry_hash = compute_geometry_hash(board)
        entry = CachedBoardEntry(
            board_token=board_token,
            filename=safe_name,
            board=board,
            intent=intent,
            geometry_hash=geometry_hash,
        )
        cache.put(entry)
        if force_refresh and return_path_cache is not None:
            return_path_cache.clear(geometry_hash)
    elif not entry.geometry_hash:
        entry.geometry_hash = compute_geometry_hash(entry.board)

    board = entry.board
    rails_payload, default_rail = _build_rails_payload(board, entry.intent)
    layers = [layer.name for layer in board.copper_layers()]
    return {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": entry.geometry_hash,
        "cache_hit": cache_hit,
        "filename": entry.filename,
        "board_summary": {
            "board_name": board.name,
            "layers": layers,
            "layer_displays": [layer_display_name(name) for name in layers],
            "bbox_mm": _board_bbox_list(board),
            "counts": {
                "copper_layers": len(layers),
                "nets": len(board.nets),
                "traces": len(board.traces),
                "vias": len(board.vias),
                "polygons": len(board.polygons),
                "pads": len(board.pads),
                "keepouts": len(board.keepouts),
            },
        },
        "rails": rails_payload,
        "default_rail": default_rail,
    }


def _resolve_cached_rail_inputs(
    entry: CachedBoardEntry,
    req: dict[str, Any],
) -> tuple[str, list[str], list[str], float, float]:
    from eprjphys.cli.main import _pick_default_rail

    board = entry.board
    intent = entry.intent
    net_raw = req.get("net")
    if net_raw is not None and not isinstance(net_raw, str):
        raise BridgeValidationError("Parameter 'net' must be a string.")
    net_str = net_raw.strip() if isinstance(net_raw, str) and net_raw.strip() else None

    if net_str is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = _pick_default_rail(board, intent)
    else:
        target_net = net_str
        matching = next((r for r in intent.rails if r.net == net_str), None)
        pad_refs = sorted(dict.fromkeys(p.refdes for p in board.pads_on_net(net_str) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs] if matching is not None else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        if not auto_snk and len(auto_src) >= 2:
            auto_snk = auto_src[1:]
            auto_src = auto_src[:1]
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    valid_net_refs = sorted(
        dict.fromkeys(p.refdes for p in board.pads_on_net(target_net) if p.refdes)
    )
    valid_ref_set = set(valid_net_refs)

    req_src = req.get("source_refs")
    req_snk = req.get("sink_refs")
    if req_src is not None and not isinstance(req_src, list):
        raise BridgeValidationError("Parameter 'source_refs' must be a list of designators.")
    if req_snk is not None and not isinstance(req_snk, list):
        raise BridgeValidationError("Parameter 'sink_refs' must be a list of designators.")

    srcs = [str(s).strip() for s in req_src if str(s).strip()] if isinstance(req_src, list) else []
    snks = [str(s).strip() for s in req_snk if str(s).strip()] if isinstance(req_snk, list) else []

    if srcs:
        missing_src = [r for r in srcs if r not in valid_ref_set]
        if missing_src:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"source_refs {missing_src} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的供电端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_src)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择供电端，或留空交由系统自动识别"],
            )
    if snks:
        missing_snk = [r for r in snks if r not in valid_ref_set]
        if missing_snk:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"sink_refs {missing_snk} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的负载端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_snk)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择负载端，或留空交由系统自动识别"],
            )

    final_src = sorted(dict.fromkeys(srcs or auto_src))
    final_snk = sorted(dict.fromkeys(snks or auto_snk))
    overlap_refs = sorted(set(final_src) & set(final_snk))
    if overlap_refs:
        raise BridgeValidationError(
            f"source_refs and sink_refs overlap on net '{target_net}': {overlap_refs}",
            error_code="INVALID_PARAM",
            user_title="供电端与负载端器件重复",
            user_message=f"器件 {', '.join(overlap_refs)} 不能同时作为供电端和负载端。",
            hints=["请将供电端和负载端分别指定为不同的器件编号"],
        )

    if not final_src or not final_snk:
        raise BridgeValidationError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk}).",
            error_code="NO_ANALYZABLE_RAIL",
        )

    v_raw = req.get("voltage_v")
    i_raw = req.get("current_a")
    voltage_v = (
        _parse_finite_float(
            v_raw, "voltage_v", min_val=0.0, max_val=MAX_VOLTAGE_V, exclusive_min=True
        )
        if v_raw is not None
        else float(auto_v)
    )
    current_a = (
        _parse_finite_float(
            i_raw, "current_a", min_val=0.0, max_val=MAX_CURRENT_A, exclusive_min=True
        )
        if i_raw is not None
        else float(auto_i)
    )
    return target_net, final_src, final_snk, voltage_v, current_a


def _build_analysis_cache_key(
    *,
    geometry_hash: str,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    explicit_sinks: bool,
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
) -> str:
    """Canonical SHA-256 cache key for `/api/v1/analyze` (intentionally excludes `top_n`)."""
    canonical = {
        "schema": CACHE_SCHEMA_VERSION,
        "geometry_hash": geometry_hash,
        "net": target_net,
        "source_refs": sorted(srcs),
        "sink_refs": sorted(snks),
        "explicit_sinks": bool(explicit_sinks),
        "voltage_v": round(float(voltage_v), 6),
        "current_a": round(float(current_a), 6),
        "dx_mm": round(float(dx_mm), 6),
        "coupled": bool(coupled),
        "skip_return_path": bool(skip_return_path),
        "ambient_temp_c": round(float(ambient_temp_c), 4),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


def _build_findings_list(
    *,
    target_net: str,
    voltage_v: float,
    ambient_temp_c: float,
    hotspots: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    splits: list[dict[str, Any]],
    coupled_res: CoupledElectroThermal25DResult | None,
) -> list[dict[str, Any]]:
    """Build a unified, DRC-style prioritized list of actionable PCB findings."""
    findings: list[dict[str, Any]] = []

    if coupled_res is not None:
        th = coupled_res.thermal_result
        t_sev = grade_temperature(
            th.peak_temp_c,
            ambient_temp_c,
            thermal_runaway_risk=coupled_res.thermal_runaway_risk,
        )
        if coupled_res.thermal_runaway_risk or t_sev != "ok":
            top_th = th.hotspots[0] if th.hotspots else None
            tx = float(top_th.x_mm) if top_th is not None else 0.0
            ty = float(top_th.y_mm) if top_th is not None else 0.0
            tlayer = (
                top_th.layer
                if top_th is not None
                else (th.layer_names[0] if th.layer_names else "")
            )
            tlayer_cn = layer_display_name(tlayer)
            rise = float(coupled_res.peak_temp_rise_c)
            if coupled_res.thermal_runaway_risk:
                title = f"存在热失控风险（峰值 {th.peak_temp_c:.1f}°C）"
                explanation = (
                    f"网络 {target_net} 在电热耦合迭代中温升持续发散或超过安全上限"
                    f"（峰值 {th.peak_temp_c:.1f}°C，温升 +{rise:.1f}°C），"
                    "铜阻随温度升高引发恶性发热循环。"
                )
                fix = (
                    "请立即核对工作电流是否超出预期，"
                    "并大幅加宽主干铜皮、增厚铜箔或并联多颗载流/散热过孔。"
                )
            else:
                title = f"局部温升偏高（{th.peak_temp_c:.1f}°C / +{rise:.1f}°C）"
                explanation = (
                    f"网络 {target_net} 在{tlayer_cn} ({tx:.2f}, {ty:.2f}) mm 附近稳态温度约 "
                    f"{th.peak_temp_c:.1f}°C"
                    f"（相对环境 {ambient_temp_c:.0f}°C 温升 +{rise:.1f}°C）。"
                )
                fix = "建议在高温区域扩大散热铺铜并增加散热过孔，将热量导通到其他铜层。"
            findings.append(
                {
                    "id": make_finding_id("thermal", target_net, tlayer, tx, ty),
                    "category": "thermal",
                    "rule": "温升检查",
                    "severity_level": "error" if coupled_res.thermal_runaway_risk else t_sev,
                    "title": title,
                    "net": target_net,
                    "layer": tlayer,
                    "layer_display": tlayer_cn,
                    "explanation": explanation,
                    "fix_suggestion": fix,
                    "x_mm": _q0(tx, PREC_MM),
                    "y_mm": _q0(ty, PREC_MM),
                    "x_mil": _mm_to_mil(tx),
                    "y_mil": _mm_to_mil(ty),
                    "zoom_box_mil": _zoom_box_mil(tx, ty),
                }
            )

    for v in vias:
        if v["status"] not in {"OVERLOAD", "WARNING"}:
            continue
        findings.append(
            {
                "id": make_finding_id(
                    "via", v["net"], v["start_layer"], v["x_mm"], v["y_mm"], v["via_id"]
                ),
                "category": "via",
                "rule": "过孔载流",
                "severity_level": v["severity_level"],
                "title": v["title"],
                "net": v["net"],
                "layer": f"{v['start_layer']}->{v['end_layer']}",
                "layer_display": v["layer_display"],
                "explanation": v["explanation"],
                "fix_suggestion": v["fix_suggestion"],
                "x_mm": v["x_mm"],
                "y_mm": v["y_mm"],
                "x_mil": v["x_mil"],
                "y_mil": v["y_mil"],
                "zoom_box_mil": v["zoom_box_mil"],
            }
        )

    for h in hotspots:
        if h["severity_level"] == "ok":
            continue
        findings.append(
            {
                "id": make_finding_id("ir_drop", target_net, h["layer"], h["x_mm"], h["y_mm"]),
                "category": "ir_drop",
                "rule": "电源压降/载流",
                "severity_level": h["severity_level"],
                "title": h["title"],
                "net": target_net,
                "layer": h["layer"],
                "layer_display": h["layer_display"],
                "explanation": h["explanation"],
                "fix_suggestion": h["fix_suggestion"],
                "x_mm": h["x_mm"],
                "y_mm": h["y_mm"],
                "x_mil": h["x_mil"],
                "y_mil": h["y_mil"],
                "zoom_box_mil": h["zoom_box_mil"],
            }
        )

    for sp in splits:
        findings.append(
            {
                "id": make_finding_id(
                    "return_path", sp["net"], sp["layer"], sp["x_mm"], sp["y_mm"], sp["kind"]
                ),
                "category": "return_path",
                "rule": "地平面回流",
                "severity_level": sp["severity_level"],
                "title": sp["title"],
                "net": sp["net"],
                "layer": sp["layer"],
                "layer_display": sp["layer_display"],
                "explanation": sp["explanation"],
                "fix_suggestion": sp["fix_suggestion"],
                "x_mm": sp["x_mm"],
                "y_mm": sp["y_mm"],
                "x_mil": sp["x_mil"],
                "y_mil": sp["y_mil"],
                "zoom_box_mil": sp["zoom_box_mil"],
            }
        )

    cat_order = {"thermal": 0, "via": 1, "ir_drop": 2, "return_path": 3}
    findings.sort(
        key=lambda item: (
            SEVERITY_RANK.get(item["severity_level"], 2),
            cat_order.get(item["category"], 9),
            str(item.get("net", "")),
            str(item.get("layer", "")),
            float(item.get("x_mm", 0.0)),
            float(item.get("y_mm", 0.0)),
            str(item.get("id", "")),
        )
    )
    return findings


def _compute_full_analysis_payload(
    entry: CachedBoardEntry,
    *,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
    explicit_sinks: bool,
    force_refresh: bool,
    return_path_cache: _ReturnPathCache | None,
) -> tuple[dict[str, Any], float]:
    """Run 2.5D solvers and build the full cached payload (up to CACHE_ITEM_CAP)."""
    t0 = time.perf_counter()
    board = entry.board
    geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
    entry.geometry_hash = geometry_hash

    coupled_res: CoupledElectroThermal25DResult | None = None
    if coupled:
        coupled_res = solve_coupled_electro_thermal_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            top_n_hotspots=CACHE_ITEM_CAP,
            auto_coarsen=True,
            ignore_disconnected_sinks=not explicit_sinks,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        ir_res = solve_dc_ir_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=CACHE_ITEM_CAP,
            auto_coarsen=True,
            ignore_disconnected_sinks=not explicit_sinks,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=CACHE_ITEM_CAP,
        )

    rp_rep: BoardReturnPathReport | None = None
    if not skip_return_path:
        if return_path_cache is not None and not force_refresh:
            rp_rep = return_path_cache.get(geometry_hash)
        if rp_rep is None:
            rp_rep = scan_board_return_paths(board)
            if return_path_cache is not None:
                return_path_cache.put(geometry_hash, rp_rep)

    # Generate Shapely-verified additive patches from solver outputs.
    ir_hs = [
        IrDropHotspot(
            net=target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in ir_res.hotspots[:20]
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=target_net,
            )
            for h in coupled_res.thermal_result.hotspots[:20]
        ]
        if coupled_res is not None
        else []
    )
    via_pad_lookup = {
        (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir_res.via_currents
    }
    flagged_vias = [v for v in via_rep.assessments if v.status in {"WARNING", "OVERLOAD"}]
    ov_specs = [
        OverloadedViaSpec(
            net=v.net or target_net,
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
        for v in flagged_vias[:20]
    ]
    patch_res = generate_additive_patches(
        board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_specs,
        return_path_crossings=rp_rep.crossings[:20] if rp_rep is not None else (),
    )

    hotspots_payload = []
    for h in ir_res.hotspots[:CACHE_ITEM_CAP]:
        desc = describe_hotspot(
            net=target_net,
            layer=h.layer,
            x_mm=float(h.x_mm),
            y_mm=float(h.y_mm),
            current_density_a_mm2=float(h.current_density_a_per_mm2),
            drop_mv=float(h.ir_drop_mv),
            nominal_voltage_v=voltage_v,
        )
        hotspots_payload.append(
            {
                "rank": h.rank,
                "layer": h.layer,
                "layer_display": desc["layer_display"],
                "x_mm": _q0(h.x_mm, PREC_MM),
                "y_mm": _q0(h.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(h.x_mm),
                "y_mil": _mm_to_mil(h.y_mm),
                "zoom_box_mil": _zoom_box_mil(h.x_mm, h.y_mm),
                "current_density_a_mm2": _q0(h.current_density_a_per_mm2, PREC_J),
                "drop_mv": _q0(h.ir_drop_mv, PREC_MV),
                "voltage_drop_pct": desc["voltage_drop_pct"],
                "severity_level": desc["severity_level"],
                "title": desc["title"],
                "explanation": desc["explanation"],
                "fix_suggestion": desc["fix_suggestion"],
            }
        )

    # Slice from full `via_rep.assessments` so coupled & uncoupled modes respect any top_n <= 200.
    vias_source = flagged_vias if flagged_vias else via_rep.assessments
    vias_payload = []
    for v in vias_source[:CACHE_ITEM_CAP]:
        pad_mm = via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0)
        via_net = v.net or target_net
        vdesc = describe_via(
            via_id=v.via_id,
            net=via_net,
            x_mm=float(v.x_mm),
            y_mm=float(v.y_mm),
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=float(v.abs_current_a),
            rated_current_a=float(v.rated_current_a),
            utilization=float(v.utilization),
            status=v.status,
            estimated_temp_rise_c=float(v.estimated_temp_rise_c),
            recommended_additional_vias=int(v.recommended_additional_vias),
            drill_mm=float(v.drill_mm),
        )
        vias_payload.append(
            {
                "via_id": v.via_id,
                "net": via_net,
                "start_layer": v.start_layer,
                "end_layer": v.end_layer,
                "layer_display": vdesc["layer_display"],
                "x_mm": _q0(v.x_mm, PREC_MM),
                "y_mm": _q0(v.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(v.x_mm),
                "y_mil": _mm_to_mil(v.y_mm),
                "zoom_box_mil": _zoom_box_mil(v.x_mm, v.y_mm),
                "current_a": _q0(v.abs_current_a, PREC_A),
                "max_current_a": _q0(v.rated_current_a, PREC_A),
                "utilization": _q0(v.utilization, 3),
                "drill_mm": _q0(v.drill_mm, PREC_MM),
                "pad_mm": _q0(pad_mm, PREC_MM),
                "status": v.status,
                "severity_level": vdesc["severity_level"],
                "estimated_temp_rise_c": _q0(v.estimated_temp_rise_c, PREC_TEMP_C),
                "recommended_additional_vias": int(v.recommended_additional_vias),
                "title": vdesc["title"],
                "explanation": vdesc["explanation"],
                "fix_suggestion": vdesc["fix_suggestion"],
            }
        )

    rp_payload = []
    if rp_rep is not None:
        for cr in rp_rep.crossings[:CACHE_ITEM_CAP]:
            mx = 0.5 * (cr.start_mm[0] + cr.end_mm[0])
            my = 0.5 * (cr.start_mm[1] + cr.end_mm[1])
            stitch_pt = cr.suggested_stitching_via_mm
            rdesc = describe_return_path(
                net=cr.net,
                layer=cr.layer,
                ref_layer=cr.ref_layer,
                kind=cr.kind.value,
                length_mm=float(cr.length_mm),
                severity_score=float(cr.severity_score),
                stitching_net=cr.stitching_net,
            )
            rp_payload.append(
                {
                    "net": cr.net,
                    "layer": cr.layer,
                    "layer_display": rdesc["layer_display"],
                    "ref_layer": cr.ref_layer,
                    "ref_layer_display": rdesc["ref_layer_display"],
                    "kind": cr.kind.value,
                    "kind_label": rdesc["kind_label"],
                    "length_mm": _q0(cr.length_mm, PREC_MM),
                    "stitching_net": cr.stitching_net or "GND",
                    "severity": _q0(cr.severity_score, 3),
                    "severity_level": rdesc["severity_level"],
                    "x_mm": _q0(mx, PREC_MM),
                    "y_mm": _q0(my, PREC_MM),
                    "x_mil": _mm_to_mil(mx),
                    "y_mil": _mm_to_mil(my),
                    "zoom_box_mil": _zoom_box_mil(mx, my),
                    "stitch_via_mil": (
                        {
                            "x_mil": _mm_to_mil(stitch_pt[0]),
                            "y_mil": _mm_to_mil(stitch_pt[1]),
                        }
                        if stitch_pt is not None
                        else None
                    ),
                    "message": cr.note,
                    "title": rdesc["title"],
                    "explanation": rdesc["explanation"],
                    "fix_suggestion": rdesc["fix_suggestion"],
                }
            )

    patches_payload = []
    for p in patch_res.patches:
        native_ok = p.kind in _NATIVE_VIA_PATCH_KINDS
        if native_ok:
            px_mm = float(p.params["x_mm"])
            py_mm = float(p.params["y_mm"])
            drill_mm = float(p.params.get("drill_mm", 0.3))
            pad_mm = float(p.params.get("pad_mm", max(drill_mm * 2.0, 0.5)))
            hole_mil = max(round(drill_mm * MM_TO_MIL, 2), 4.0)
            diameter_mil = max(round(pad_mm * MM_TO_MIL, 2), round(hole_mil + 4.0, 2))
            if diameter_mil <= hole_mil:
                diameter_mil = round(hole_mil + 4.0, 2)
        else:
            start = p.params.get("start_mm", (0.0, 0.0))
            end = p.params.get("end_mm", (0.0, 0.0))
            px_mm = 0.5 * (float(start[0]) + float(end[0]))
            py_mm = 0.5 * (float(start[1]) + float(end[1]))
            hole_mil = None
            diameter_mil = None

        pdesc = describe_patch(
            kind=p.kind.value,
            net=p.net,
            layer=p.layer,
            x_mm=px_mm,
            y_mm=py_mm,
            native_supported=native_ok,
            params=dict(p.params),
        )
        patches_payload.append(
            {
                "patch_id": p.patch_id,
                "kind": p.kind.value,
                "kind_label": pdesc["kind_label"],
                "net": p.net,
                "layer": p.layer,
                "layer_display": pdesc["layer_display"],
                "start_layer": p.params.get("start_layer"),
                "end_layer": p.params.get("end_layer"),
                "description": p.rationale or f"{p.kind.value} on {p.net} ({p.layer})",
                "title": pdesc["title"],
                "explanation": pdesc["explanation"],
                "fix_suggestion": pdesc["fix_suggestion"],
                "x_mm": _q0(px_mm, PREC_MM),
                "y_mm": _q0(py_mm, PREC_MM),
                "x_mil": _mm_to_mil(px_mm),
                "y_mil": _mm_to_mil(py_mm),
                "hole_mil": hole_mil,
                "diameter_mil": diameter_mil,
                "zoom_box_mil": _zoom_box_mil(px_mm, py_mm),
                "native_supported": native_ok,
            }
        )

    downgraded_payload = []
    for d in patch_res.downgrade_advice:
        ddesc = describe_downgraded(
            kind=d.kind.value,
            net=d.net,
            layer=d.layer,
            x_mm=float(d.x_mm),
            y_mm=float(d.y_mm),
            blocking_reason=d.blocking_reason,
        )
        downgraded_payload.append(
            {
                "candidate_id": d.candidate_id,
                "kind": d.kind.value,
                "kind_label": ddesc["kind_label"],
                "net": d.net,
                "layer": d.layer,
                "layer_display": ddesc["layer_display"],
                "x_mm": _q0(d.x_mm, PREC_MM),
                "y_mm": _q0(d.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(d.x_mm),
                "y_mil": _mm_to_mil(d.y_mm),
                "zoom_box_mil": _zoom_box_mil(d.x_mm, d.y_mm),
                "blocking_reason": d.blocking_reason,
                "blocking_reason_label": ddesc["blocking_reason_label"],
                "advice": d.advice,
                "title": ddesc["title"],
                "explanation": ddesc["explanation"],
                "fix_suggestion": ddesc["fix_suggestion"],
            }
        )

    max_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
    min_voltage_v = float(ir_res.reference_voltage_v - ir_res.max_ir_drop_v)
    peak_temp_c = (
        quantize_float(coupled_res.thermal_result.peak_temp_c, PREC_TEMP_C)
        if coupled_res is not None
        else None
    )
    peak_temp_rise_c = (
        quantize_float(coupled_res.peak_temp_rise_c, PREC_TEMP_C)
        if coupled_res is not None
        else None
    )
    actual_dx_mm = _q0(ir_res.dx_mm, 4)
    auto_coarsened = actual_dx_mm > (dx_mm * 1.01)
    thermal_runaway_risk = (
        bool(coupled_res.thermal_runaway_risk) if coupled_res is not None else False
    )
    coupled_converged = bool(coupled_res.converged) if coupled_res is not None else None
    split_total = int(rp_rep.total_crossings) if rp_rep is not None else 0

    overall = build_overall_assessment(
        net=target_net,
        voltage_v=voltage_v,
        max_drop_mv=max_drop_mv,
        peak_j_a_per_mm2=float(ir_res.peak_current_density_a_per_mm2),
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        overloaded_vias_count=int(via_rep.overloaded_count),
        warning_vias_count=int(via_rep.warning_count),
        split_crossings_count=split_total,
        proposed_patches_count=len(patches_payload),
        island_count=int(ir_res.island_count),
        thermal_runaway_risk=thermal_runaway_risk,
        auto_coarsened=auto_coarsened,
        actual_dx_mm=actual_dx_mm,
    )

    findings_payload = _build_findings_list(
        target_net=target_net,
        voltage_v=voltage_v,
        ambient_temp_c=ambient_temp_c,
        hotspots=hotspots_payload,
        vias=vias_payload,
        splits=rp_payload,
        coupled_res=coupled_res,
    )

    compute_elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    full_payload = {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": geometry_hash,
        "summary": {
            "net": target_net,
            "source_refs": sorted(srcs),
            "sink_refs": sorted(snks),
            "voltage_v": _q0(voltage_v, PREC_V),
            "current_a": _q0(current_a, PREC_A),
            "max_drop_mv": _q0(max_drop_mv, PREC_MV),
            "voltage_drop_pct": overall["voltage_drop_pct"],
            "min_voltage_v": _q0(min_voltage_v, 5),
            "peak_j_a_per_mm2": _q0(ir_res.peak_current_density_a_per_mm2, PREC_J),
            "ambient_temp_c": _q0(ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": peak_temp_c,
            "peak_temp_rise_c": peak_temp_rise_c,
            "actual_dx_mm": actual_dx_mm,
            "auto_coarsened": auto_coarsened,
            "island_count": int(ir_res.island_count),
            "thermal_runaway_risk": thermal_runaway_risk,
            "coupled_converged": coupled_converged,
            "health_level": overall["health_level"],
            "overall_summary": overall["overall_summary"],
            "top_actions": overall["top_actions"],
            "solver_backend": ir_res.solver_used,
            "overloaded_vias_count": int(via_rep.overloaded_count),
            "warning_vias_count": int(via_rep.warning_count),
            "total_vias_count": int(via_rep.total_vias),
            "split_crossings_count": split_total,
            "proposed_patches_count": len(patches_payload),
            "skipped_sinks": sorted(ir_res.skipped_sinks),
            "cache_hit": False,
        },
        "bbox_mm": _board_bbox_list(board),
        "layers": [layer.name for layer in board.copper_layers()],
        "hotspots": hotspots_payload,
        "overloaded_vias": vias_payload,
        "return_path_violations": rp_payload,
        "patches": patches_payload,
        "downgraded": downgraded_payload,
        "findings": findings_payload,
        "heatmaps": _build_heatmaps_payload(ir_res, coupled_res, coupled_requested=coupled),
    }
    return full_payload, compute_elapsed_ms


def _materialize_analysis_response(
    cache_entry: dict[str, Any],
    *,
    top_n: int,
    request_t0: float,
    cache_hit: bool,
    cache_source: str,
    board_token: str,
    include_timing: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Slice a cached full payload to `top_n` and isolate volatile timings into HTTP headers."""
    full = cache_entry["payload"]
    full_hotspots: list[dict[str, Any]] = full["hotspots"]
    full_vias: list[dict[str, Any]] = full["overloaded_vias"]
    full_splits: list[dict[str, Any]] = full["return_path_violations"]
    full_findings: list[dict[str, Any]] = full["findings"]

    hotspots = full_hotspots[:top_n]
    vias = full_vias[:top_n]
    splits = full_splits[:top_n]
    findings = full_findings[: max(top_n * 3, 20)]

    elapsed_ms = _q0((time.perf_counter() - request_t0) * 1000.0, 2)
    compute_ms = _q0(float(cache_entry.get("compute_elapsed_ms", 0.0)), 2)
    cached_ts = float(cache_entry.get("cached_ts", time.time()))
    age_s = 0.0 if not cache_hit else _q0(max(0.0, time.time() - cached_ts), 2)

    summary = dict(full["summary"])
    summary.pop("elapsed_ms", None)
    summary["cache_hit"] = bool(cache_hit)
    summary["counts"] = {
        "hotspots": {"total": len(full_hotspots), "shown": len(hotspots)},
        "vias": {"total": len(full_vias), "shown": len(vias)},
        "splits": {"total": int(summary["split_crossings_count"]), "shown": len(splits)},
    }

    cache_meta: dict[str, Any] = {
        "hit": bool(cache_hit),
        "source": cache_source,
        "cache_key": str(cache_entry["cache_key"])[:16],
    }
    if include_timing:
        summary["elapsed_ms"] = elapsed_ms
        cache_meta["cached_at"] = str(cache_entry["cached_at"])
        cache_meta["age_s"] = age_s
        cache_meta["compute_elapsed_ms"] = compute_ms

    timing_headers = {
        "X-EprjPhys-Elapsed-Ms": f"{elapsed_ms:.2f}",
        "X-EprjPhys-Compute-Ms": f"{compute_ms:.2f}",
        "X-EprjPhys-Cache-Age-S": f"{age_s:.2f}",
    }

    payload = {
        "ok": True,
        "board_token": board_token,
        "geometry_hash": full["geometry_hash"],
        "cache": cache_meta,
        "summary": summary,
        "bbox_mm": full["bbox_mm"],
        "layers": full["layers"],
        "hotspots": hotspots,
        "overloaded_vias": vias,
        "return_path_violations": splits,
        "patches": full["patches"],
        "downgraded": full["downgraded"],
        "findings": findings,
        "heatmaps": full["heatmaps"],
    }
    return payload, timing_headers


def _analyze_cached_board_with_headers(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    t0 = time.perf_counter()
    token_raw = req.get("board_token")
    if token_raw is not None and not isinstance(token_raw, str):
        raise BridgeValidationError("Parameter 'board_token' must be a string.")
    token = (token_raw or "").strip()
    if not token:
        raise BridgeValidationError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = _parse_finite_float(
        req.get("dx_mm", 0.5),
        "dx_mm",
        min_val=MIN_DX_MM,
        max_val=MAX_DX_MM,
    )
    coupled = bool(req.get("coupled", False))
    skip_return_path = bool(req.get("skip_return_path", False))
    top_n = _parse_bounded_int(
        req.get("top_n", 10),
        "top_n",
        min_val=MIN_TOP_N,
        max_val=MAX_TOP_N,
    )
    ambient_temp_c = _parse_finite_float(
        req.get("ambient_temp_c", 25.0),
        "ambient_temp_c",
        min_val=MIN_AMBIENT_TEMP_C,
        max_val=MAX_AMBIENT_TEMP_C,
    )
    force_refresh = bool(req.get("force_refresh", False))
    include_timing = bool(req.get("include_timing", False))
    explicit_sinks = isinstance(req.get("sink_refs"), list) and len(req["sink_refs"]) > 0

    geometry_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
    entry.geometry_hash = geometry_hash

    cache_key = _build_analysis_cache_key(
        geometry_hash=geometry_hash,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        explicit_sinks=explicit_sinks,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=skip_return_path,
        ambient_temp_c=ambient_temp_c,
    )

    if analysis_cache is not None and not force_refresh:
        cached_entry, source = analysis_cache.get(cache_key, record_miss=False)
        if cached_entry is not None:
            return _materialize_analysis_response(
                cached_entry,
                top_n=top_n,
                request_t0=t0,
                cache_hit=True,
                cache_source=source,
                board_token=entry.board_token,
                include_timing=include_timing,
            )

    key_lock = key_lock_getter(cache_key) if key_lock_getter is not None else threading.Lock()
    with key_lock:
        if analysis_cache is not None and not force_refresh:
            cached_entry, source = analysis_cache.get(cache_key)
            if cached_entry is not None:
                return _materialize_analysis_response(
                    cached_entry,
                    top_n=top_n,
                    request_t0=t0,
                    cache_hit=True,
                    cache_source=source,
                    board_token=entry.board_token,
                    include_timing=include_timing,
                )

        if solve_semaphore is not None:
            solve_semaphore.acquire()
        try:
            full_payload, compute_elapsed_ms = _compute_full_analysis_payload(
                entry,
                target_net=target_net,
                srcs=srcs,
                snks=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                dx_mm=dx_mm,
                coupled=coupled,
                skip_return_path=skip_return_path,
                ambient_temp_c=ambient_temp_c,
                explicit_sinks=explicit_sinks,
                force_refresh=force_refresh,
                return_path_cache=return_path_cache,
            )
        finally:
            if solve_semaphore is not None:
                solve_semaphore.release()

        now_ts = time.time()
        cache_record = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "cache_key": cache_key,
            "geometry_hash": geometry_hash,
            "board_token": entry.board_token,
            "cached_at": datetime.fromtimestamp(now_ts, tz=UTC).isoformat(),
            "cached_ts": now_ts,
            "compute_elapsed_ms": compute_elapsed_ms,
            "payload": full_payload,
        }
        if analysis_cache is not None:
            analysis_cache.put(cache_key, cache_record)

    return _materialize_analysis_response(
        cache_record,
        top_n=top_n,
        request_t0=t0,
        cache_hit=False,
        cache_source="computed",
        board_token=entry.board_token,
        include_timing=include_timing,
    )


def _analyze_cached_board(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
) -> dict[str, Any]:
    payload, _ = _analyze_cached_board_with_headers(
        cache,
        req,
        analysis_cache=analysis_cache,
        return_path_cache=return_path_cache,
        solve_semaphore=solve_semaphore,
        key_lock_getter=key_lock_getter,
    )
    return payload


class BridgeServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server carrying shared board, return-path, and analysis caches."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        cache: BoardCache | None = None,
        analysis_cache: AnalysisCache | None = None,
        cache_dir: Path | str | None = None,
        max_body_bytes: int = MAX_BODY_BYTES,
        quiet: bool = False,
    ) -> None:
        self.board_cache: BoardCache = cache if cache is not None else BoardCache(max_entries=8)
        self.analysis_cache: AnalysisCache = (
            analysis_cache
            if analysis_cache is not None
            else AnalysisCache(max_entries=32, cache_dir=cache_dir)
        )
        self.return_path_cache: _ReturnPathCache = _ReturnPathCache(max_entries=16)
        self.solve_semaphore: threading.Semaphore = threading.Semaphore(MAX_CONCURRENT_SOLVES)
        self._key_locks_guard = threading.Lock()
        self._key_locks: weakref.WeakValueDictionary[str, _KeyLock] = (
            weakref.WeakValueDictionary()
        )
        self.max_body_bytes: int = int(max_body_bytes)
        self.quiet: bool = quiet
        super().__init__(server_address, _BridgeRequestHandler)

    def get_key_lock(self, cache_key: str) -> threading.Lock:
        with self._key_locks_guard:
            wrapper = self._key_locks.get(cache_key)
            if wrapper is None:
                wrapper = _KeyLock()
                self._key_locks[cache_key] = wrapper
            return wrapper.lock


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-Filename, X-Force-Refresh",
        )
        self.send_header(
            "Access-Control-Expose-Headers",
            "X-EprjPhys-Elapsed-Ms, X-EprjPhys-Compute-Ms, X-EprjPhys-Cache-Age-S",
        )
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = dumps_canonical(payload).encode("utf-8")
        try:
            self.send_response(status)
            self._send_cors_headers()
            if extra_headers:
                for hdr_k, hdr_v in extra_headers.items():
                    self.send_header(hdr_k, hdr_v)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        if isinstance(exc, BridgeValidationError):
            envelope = translate_bridge_error(
                exc,
                status=int(status),
                error_code=exc.error_code,
                user_title=exc.user_title,
                user_message=exc.user_message,
                hints=exc.hints,
                recoverable=exc.recoverable,
            )
        else:
            envelope = translate_bridge_error(exc, status=int(status))
        if error_type is not None:
            envelope["error_type"] = error_type
        self._send_json(status, envelope)

    def _read_chunked_body(self) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise BridgeValidationError("Unexpected EOF while reading chunked request body.")
            size_token = line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise BridgeValidationError(f"Invalid chunk size line: {line!r}") from exc
            if chunk_size < 0:
                raise BridgeValidationError("Negative chunk size in chunked request body.")
            if chunk_size == 0:
                # Drain optional trailers until blank line.
                while True:
                    trailer = self.rfile.readline(65536)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > self.server.max_body_bytes:
                raise OverflowError(
                    f"Chunked request body exceeds limit ({self.server.max_body_bytes} bytes)."
                )
            data = self.rfile.read(chunk_size)
            if len(data) != chunk_size:
                raise BridgeValidationError("Truncated chunk in chunked request body.")
            chunks.append(data)
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise BridgeValidationError("Missing CRLF terminator after chunk data.")
        return b"".join(chunks)

    def _read_body(self) -> bytes:
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked_body()
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise BridgeValidationError("Invalid Content-Length header.") from exc
        if length < 0:
            raise BridgeValidationError("Content-Length must be non-negative.")
        if length > self.server.max_body_bytes:
            raise OverflowError(
                f"Request body ({length} bytes) exceeds limit ({self.server.max_body_bytes} bytes)."
            )
        return self.rfile.read(length) if length > 0 else b""

    def do_OPTIONS(self) -> None:  # noqa: N802
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "eprjphys",
                    "version": __version__,
                    "solver_stack": _solver_stack_status(),
                    "cached_boards": len(self.server.board_cache),
                    "cached_analyses": len(self.server.analysis_cache),
                    "cache_stats": self.server.analysis_cache.stats(),
                },
            )
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            body = self._read_body()
            if path == "/api/v1/inspect":
                self._handle_inspect(body)
                return
            if path == "/api/v1/analyze":
                self._handle_analyze(body)
                return
            if path == "/api/v1/cache/clear":
                self._handle_cache_clear(body)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except OverflowError as exc:
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
        except BoardTokenNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except (
            BridgeValidationError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
            binascii.Error,
            zipfile.BadZipFile,
        ) as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)

    def _handle_inspect(self, body: bytes) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        header_refresh = (self.headers.get("X-Force-Refresh") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if ctype == "application/json":
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise BridgeValidationError(
                    "JSON body must be an object with filename and content_base64.",
                    error_code="INVALID_FILE",
                )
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
        else:
            raw_bytes = body
            filename = self.headers.get("X-Filename") or "board.epro2"
            force_refresh = header_refresh

        payload = _inspect_board_bytes(
            self.server.board_cache,
            raw_bytes,
            filename,
            force_refresh=force_refresh,
            return_path_cache=self.server.return_path_cache,
        )
        self._send_json(HTTPStatus.OK, payload)

    def _handle_analyze(self, body: bytes) -> None:
        if not body:
            raise BridgeValidationError("Missing JSON request body for /api/v1/analyze.")
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise BridgeValidationError("Analyze payload must be a JSON object.")
        payload, timing_headers = _analyze_cached_board_with_headers(
            self.server.board_cache,
            data,
            analysis_cache=self.server.analysis_cache,
            return_path_cache=self.server.return_path_cache,
            solve_semaphore=self.server.solve_semaphore,
            key_lock_getter=self.server.get_key_lock,
        )
        self._send_json(HTTPStatus.OK, payload, extra_headers=timing_headers)

    def _handle_cache_clear(self, body: bytes) -> None:
        data: dict[str, Any] = {}
        if body:
            parsed = json.loads(body.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise BridgeValidationError("Cache clear payload must be a JSON object.")
            data = parsed

        board_token = data.get("board_token")
        geometry_hash = data.get("geometry_hash")
        clear_boards = bool(data.get("clear_boards", False))

        if board_token is not None and not isinstance(board_token, str):
            raise BridgeValidationError("Parameter 'board_token' must be a string.")
        if geometry_hash is not None and not isinstance(geometry_hash, str):
            raise BridgeValidationError("Parameter 'geometry_hash' must be a string.")

        tok_clean = (
            board_token.strip()
            if isinstance(board_token, str) and board_token.strip()
            else None
        )
        gh_clean = (
            geometry_hash.strip()
            if isinstance(geometry_hash, str) and geometry_hash.strip()
            else None
        )

        if tok_clean is not None and gh_clean is None:
            entry = self.server.board_cache.get(tok_clean)
            if entry is not None and entry.geometry_hash:
                gh_clean = entry.geometry_hash

        cleared_analyses = self.server.analysis_cache.clear(
            geometry_hash=gh_clean,
            board_token=tok_clean,
        )
        if tok_clean is None and gh_clean is None:
            cleared_rp = self.server.return_path_cache.clear()
        elif gh_clean is not None:
            cleared_rp = self.server.return_path_cache.clear(gh_clean)
        else:
            cleared_rp = 0

        cleared_boards = 0
        if clear_boards:
            cleared_boards = self.server.board_cache.clear(
                board_token=tok_clean,
                geometry_hash=gh_clean,
            )

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "cleared_analyses": cleared_analyses,
                "cleared_boards": cleared_boards,
                "cleared_return_paths": cleared_rp,
            },
        )


def create_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    cache: BoardCache | None = None,
    analysis_cache: AnalysisCache | None = None,
    cache_dir: Path | str | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    quiet: bool = False,
) -> BridgeServer:
    """Instantiate a configured `BridgeServer` (pass `port=0` for an ephemeral test port)."""
    return BridgeServer(
        (host, int(port)),
        cache=cache,
        analysis_cache=analysis_cache,
        cache_dir=cache_dir,
        max_body_bytes=max_body_bytes,
        quiet=quiet,
    )


def run_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
    cache_dir: Path | str | None = None,
) -> int:
    """Start the local HTTP bridge server and block until interrupted (Ctrl+C)."""
    resolved_cache_dir = _default_disk_cache_dir() if cache_dir is None else Path(cache_dir)
    server = create_bridge_server(
        host=host,
        port=port,
        cache_dir=resolved_cache_dir,
        quiet=quiet,
    )
    bound_host, bound_port = server.server_address[:2]
    print(
        dumps_canonical(
            {
                "ok": True,
                "service": "eprjphys",
                "version": __version__,
                "url": f"http://{bound_host}:{bound_port}",
                "health": f"http://{bound_host}:{bound_port}/health",
                "cache_dir": str(resolved_cache_dir),
            }
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
