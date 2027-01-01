"""In-memory board LRU cache and two-tier encrypted analysis/audit caches."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import queue
import re
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from eprjphys.adapters.jlc_schematic import (
    extract_pinout_from_eda_netlist,
    extract_project_pinout,
    with_pcb_parity,
)
from eprjphys.core.dc_precheck import DEFAULT_POWER_GRID_CELLS
from eprjphys.core.envelope import canonical_json_fingerprint, pack_envelope
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_layers import NetLayerProfile, compute_board_net_layer_profiles
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    blind_cache_id,
    current_vault_key,
    open_bytes,
    seal_bytes,
    vault_key_fingerprint,
    vault_key_scope,
)
from eprjphys.pipeline import BoardAnalysisBundle
from eprjphys.report.board_view import build_pcb_scene
from eprjphys.solvers.board_studies import ChannelCache
from eprjphys.solvers.decap_mounting import MountingCache
from eprjphys.solvers.field_whatif import DcViaStudy, ReturnStudy
from eprjphys.solvers.gnd_return import GndPortCache
from eprjphys.solvers.impedance import BoardImpedanceReport, DiffPairCheck, ImpedanceTraceCheck
from eprjphys.solvers.layout_review import LayoutCache
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_path import (
    BoardReturnPathCrossing,
    BoardReturnPathReport,
    ReturnPathCheckResult,
    ReturnPathIssueKind,
    SplitCrossing,
)
from eprjphys.solvers.return_voids import AntipadVia

from .bridge_common import (
    _BOARD_BOX,
    _GZIP_MIN_BYTES,
    CACHE_SCHEMA_VERSION,
    VaultAccessDeniedError,
    _fast_dumps_canonical,
    _gzip_compress,
    _KeyLock,
)

_StudyT = TypeVar("_StudyT")


@dataclass(slots=True)
class CachedBoardEntry:
    MAX_RAIL_CACHE_ENTRIES: ClassVar[int] = 8

    board_token: str
    filename: str
    board: BoardGeometry
    intent: PowerIntent
    geometry_hash: str = ""
    _sealed_raw: bytes | None = field(default=None, repr=False)
    vault_fingerprint: str = field(default_factory=vault_key_fingerprint)
    last_access: float = field(default_factory=time.monotonic)
    analysis_history: list[dict] = field(default_factory=list)

    @property
    def raw_bytes(self) -> bytes | None:
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        return (
            _BOARD_BOX.open(self._sealed_raw, aad=self.board_token.encode())
            if self._sealed_raw
            else None
        )

    project_uuid: str | None = None
    document_uuid: str | None = None
    workspace_error: str | None = None
    workspace_error_detail: str | None = None
    project_name: str | None = None
    workspace_seed: str | None = None
    managed_workspace_root: str | None = None
    managed_board_path: str | None = None
    managed_source_sha256: str | None = None
    pending_board_path: str | None = None
    extra_rail_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    intent_path: str | None = None
    draft_intent: PowerIntent | None = None
    intent_source: str = "auto_draft"
    last_bundles: OrderedDict[str, BoardAnalysisBundle] = field(default_factory=OrderedDict)
    last_patches: OrderedDict[str, list[dict[str, Any]]] = field(default_factory=OrderedDict)
    discretizations: OrderedDict[tuple[float, int, str | None], CachedDiscretization] = field(
        default_factory=OrderedDict, repr=False
    )
    _grid_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _grid_inflight: dict[tuple[float, int, str | None], threading.Event] = field(
        default_factory=dict, repr=False
    )
    _grid_generation: int = field(default=0, init=False, repr=False)
    grid_hits: int = 0
    grid_misses: int = 0
    dc_via_studies: dict[str, DcViaStudy] = field(default_factory=dict)
    return_studies: dict[str, ReturnStudy] = field(default_factory=dict)
    study_lock: threading.Lock = field(default_factory=threading.Lock)
    _dc_via_inflight: dict[str, threading.Event] = field(default_factory=dict, repr=False)
    _return_inflight: dict[str, threading.Event] = field(default_factory=dict, repr=False)
    _dc_via_study_locks: dict[str, threading.Lock] = field(default_factory=dict, repr=False)
    _return_study_locks: dict[str, threading.Lock] = field(default_factory=dict, repr=False)
    _study_generation: int = field(default=0, init=False, repr=False)
    stitch_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    stitch_previews: OrderedDict = field(default_factory=OrderedDict, repr=False)
    stitch_fields: OrderedDict = field(default_factory=OrderedDict, repr=False)
    rail_solves: OrderedDict[str, tuple[BoardAnalysisBundle, list[dict[str, Any]]]] = field(
        default_factory=OrderedDict, repr=False
    )
    rp_violations_cache: OrderedDict[str, list[dict[str, Any]]] = field(
        default_factory=OrderedDict, repr=False
    )
    impedance_summary_cache: OrderedDict[str, dict[str, Any]] = field(
        default_factory=OrderedDict, repr=False
    )
    rail_scan_cache: OrderedDict[str, dict[str, Any]] = field(
        default_factory=OrderedDict, repr=False
    )
    last_inspect_payload: dict[str, Any] | None = field(default=None, repr=False)
    last_analysis_payload: dict[str, Any] | None = field(default=None, repr=False)
    last_rp_crossings: list[dict[str, Any]] = field(default_factory=list, repr=False)
    _rail_cache_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _rail_epoch: float = field(default_factory=time.monotonic, repr=False)
    port_cache: GndPortCache = field(default_factory=GndPortCache, repr=False)
    mountings: MountingCache = field(default_factory=MountingCache, repr=False)
    channels: ChannelCache = field(default_factory=ChannelCache, repr=False)
    layout_review: LayoutCache = field(default_factory=LayoutCache, repr=False)
    _scene_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _scene: dict | None = field(default=None, repr=False)
    _scene_raw_bytes: dict[bool, bytes] = field(default_factory=dict, repr=False)
    _scene_gzip_bytes: dict[bool, bytes] = field(default_factory=dict, repr=False)
    _pins_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _pins: ProjectPinNetlist | None = field(default=None, repr=False)
    _parity_pins: ProjectPinNetlist | None = field(default=None, repr=False)
    _live_pins: tuple | None = field(default=None, repr=False)
    source_sha256: str = field(default="", repr=False)
    kicad_bundle_info: dict[str, Any] | None = field(default=None, repr=False)
    schematic_diag: dict[str, Any] | None = field(default=None, repr=False)

    def live_pins(self, project, netlist):
        """Share the latest EDA netlist across topology queries and pin exports."""
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        key = project, hashlib.sha256(json.dumps(netlist, sort_keys=True).encode()).digest()
        with self._pins_lock:
            if not self._live_pins or self._live_pins[0] != key:
                self._live_pins = key, extract_pinout_from_eda_netlist(
                    netlist, project_name=project
                )
            return self._live_pins[1]

    def pcb_scene(self):
        with self._scene_lock:
            if self._scene is None:
                self._scene = build_pcb_scene(self.board)
            return self._scene

    def pcb_scene_bytes(
        self,
        *,
        enveloped: bool = False,
        gzip_encoded: bool = False,
    ) -> tuple[bytes, bool]:
        """Return cached canonical UTF-8 or gzipped `/api/v1/board/scene` bytes."""
        with self._scene_lock:
            if self._scene is None:
                self._scene = build_pcb_scene(self.board)
            raw_bytes = self._scene_raw_bytes.get(enveloped)
            if raw_bytes is None:
                payload: dict[str, Any] = {
                    "ok": True,
                    "board_token": self.board_token,
                    "scene": self._scene,
                }
                out_payload = pack_envelope(payload) if enveloped else payload
                raw_bytes = _fast_dumps_canonical(out_payload).encode("utf-8")
                self._scene_raw_bytes[enveloped] = raw_bytes
            if gzip_encoded and len(raw_bytes) > _GZIP_MIN_BYTES:
                gz_bytes = self._scene_gzip_bytes.get(enveloped)
                if gz_bytes is None:
                    gz_bytes = _gzip_compress(raw_bytes)
                    self._scene_gzip_bytes[enveloped] = gz_bytes
                return gz_bytes, True
            return raw_bytes, False

    def archive_pins(self, project: str, *, parity: bool = False) -> ProjectPinNetlist:
        # Only the sealed upload belongs to this immutable snapshot. Managed
        # files may change on disk, and live EDA netlists are separate inputs.
        if self.vault_fingerprint != vault_key_fingerprint():
            raise VaultAccessDeniedError()
        if self._sealed_raw is None:
            source = Path(self.managed_board_path) if self.managed_board_path else b""
            return extract_project_pinout(
                source, filename=self.filename, project_name=project,
                include_pcb_parity=parity, board=self.board,
            )
        with self._pins_lock:
            if self._pins is None or self._pins.project_name != project:
                self._pins = extract_project_pinout(
                    self.raw_bytes, filename=self.filename, project_name=project,
                    include_pcb_parity=False, board=self.board,
                )
                self._parity_pins = None
            if not parity:
                return self._pins
            if self._parity_pins is None:
                self._parity_pins = with_pcb_parity(self._pins, self.board)
            return self._parity_pins

    def set_last_bundle(self, net: str, bundle: BoardAnalysisBundle) -> None:
        with self._rail_cache_lock:
            self.last_bundles[net] = bundle
            self.last_bundles.move_to_end(net)
            while len(self.last_bundles) > self.MAX_RAIL_CACHE_ENTRIES:
                self.last_bundles.popitem(last=False)

    def get_last_bundle(self, net: str) -> BoardAnalysisBundle | None:
        with self._rail_cache_lock:
            bundle = self.last_bundles.get(net)
            if bundle is not None:
                self.last_bundles.move_to_end(net)
            return bundle

    def set_last_patches(self, net: str, patches: list[dict[str, Any]]) -> None:
        with self._rail_cache_lock:
            self.last_patches[net] = patches
            self.last_patches.move_to_end(net)
            while len(self.last_patches) > self.MAX_RAIL_CACHE_ENTRIES:
                self.last_patches.popitem(last=False)

    def get_last_patches(self, net: str) -> list[dict[str, Any]] | None:
        with self._rail_cache_lock:
            patches = self.last_patches.get(net)
            if patches is not None:
                self.last_patches.move_to_end(net)
            return patches

    def expire_rail_results(self, ttl: float) -> None:
        # Bound the lifetime of in-process intermediate results as well; a
        # freshly missed AnalysisCache must not serve expired rail sub-solves.
        with self._rail_cache_lock:
            now = time.monotonic()
            if now - self._rail_epoch >= ttl:
                self.rail_solves.clear()
                self.last_bundles.clear()
                self.last_patches.clear()
                self.impedance_summary_cache.clear()
                self.rp_violations_cache.clear()
                self.last_rp_crossings = []
                self._rail_epoch = now

    _net_layer_profiles: dict[str, NetLayerProfile] | None = field(
        default=None, init=False, repr=False
    )

    @property
    def net_layer_profiles(self) -> dict[str, NetLayerProfile]:
        """Share the geometry-only pass across inspect, rail switches and worker results."""
        with self._rail_cache_lock:
            if self._net_layer_profiles is None:
                self._net_layer_profiles = compute_board_net_layer_profiles(self.board)
            return self._net_layer_profiles

    @staticmethod
    def _normalize_grid_preset(preset: str | None) -> str | None:
        if preset is None:
            return None
        cleaned = str(preset).strip()
        return cleaned or None

    @classmethod
    def _discretization_key(
        cls,
        dx_mm: float,
        max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
        preset: str | None = None,
    ) -> tuple[float, int, str | None]:
        return float(dx_mm), int(max_grid_cells), cls._normalize_grid_preset(preset)

    def has_discretization(
        self,
        dx_mm: float,
        max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
        *,
        preset: str | None = None,
    ) -> bool:
        """Thread-safe check for whether a discretization for ``(dx_mm, max_grid_cells, preset)`` is cached."""
        key = self._discretization_key(dx_mm, max_grid_cells, preset)
        with self._grid_lock:
            return key in self.discretizations

    def get_discretization(
        self, dx_mm: float, max_grid_cells: int = DEFAULT_POWER_GRID_CELLS, *, preset: str | None = None
    ) -> CachedDiscretization:
        """Look up by requested pitch, effective cap, and stackup preset."""
        dx_val = float(dx_mm)
        max_cells = int(max_grid_cells)
        preset_key = self._normalize_grid_preset(preset)
        key = dx_val, max_cells, preset_key
        board = apply_stackup_preset(self.board, preset_key) if preset_key is not None else self.board
        while True:
            wait_event: threading.Event | None = None
            build_event: threading.Event | None = None
            build_gen = 0
            with self._grid_lock:
                grid = self.discretizations.get(key)
                if grid is not None:
                    try:
                        grid.check_board(board)
                    except ValueError:
                        # A changed stack-up or board invalidates the entire graph family.
                        del self.discretizations[key]
                    else:
                        self.grid_hits += 1
                        self.discretizations.move_to_end(key)
                        return grid
                wait_event = self._grid_inflight.get(key)
                if wait_event is None:
                    self.grid_misses += 1
                    build_event = threading.Event()
                    self._grid_inflight[key] = build_event
                    build_gen = self._grid_generation
            if wait_event is not None:
                while not wait_event.wait(0.05):
                    check_solver_cancelled()
                check_solver_cancelled()
                continue
            assert build_event is not None
            built_grid: CachedDiscretization | None = None
            try:
                built_grid = CachedDiscretization(board, dx_val, max_cells)
            finally:
                with self._grid_lock:
                    if built_grid is not None and self._grid_generation == build_gen:
                        self.discretizations[key] = built_grid
                        self.discretizations.move_to_end(key)
                        while len(self.discretizations) > 3:
                            self.discretizations.popitem(last=False)
                    if self._grid_inflight.get(key) is build_event:
                        del self._grid_inflight[key]
                    build_event.set()
            assert built_grid is not None
            return built_grid

    def power_grid(self, dx_mm: float, limit: int = DEFAULT_POWER_GRID_CELLS, *, intent=None):
        budget = current_performance_budget()
        if budget is not None:
            limit = max(limit, budget.max_grid_cells)
        preset = (intent or self.intent).stackup_preset
        return self.get_discretization(dx_mm, limit, preset=preset)

    def _get_or_build_study(
        self,
        study_key: str,
        builder: Callable[[], _StudyT],
        *,
        cache: dict[str, _StudyT],
        locks: dict[str, threading.Lock],
        inflight: dict[str, threading.Event],
        max_entries: int,
    ) -> tuple[_StudyT, threading.Lock, bool]:
        """Return ``(study, eval_lock, cache_hit)`` without holding ``study_lock`` across builds."""
        while True:
            wait_event: threading.Event | None = None
            build_event: threading.Event | None = None
            build_gen = 0
            with self.study_lock:
                study = cache.get(study_key)
                if study is not None:
                    eval_lock = locks.setdefault(study_key, threading.Lock())
                    return study, eval_lock, True
                wait_event = inflight.get(study_key)
                if wait_event is None:
                    build_event = threading.Event()
                    inflight[study_key] = build_event
                    build_gen = self._study_generation
            if wait_event is not None:
                while not wait_event.wait(0.05):
                    check_solver_cancelled()
                check_solver_cancelled()
                continue
            assert build_event is not None
            built_study: _StudyT | None = None
            eval_lock = threading.Lock()
            try:
                built_study = builder()
            finally:
                with self.study_lock:
                    if built_study is not None and self._study_generation == build_gen:
                        if study_key not in cache and len(cache) >= max_entries:
                            evicted_key = next(iter(cache))
                            cache.pop(evicted_key, None)
                            locks.pop(evicted_key, None)
                        cache[study_key] = built_study
                        locks[study_key] = eval_lock
                    if inflight.get(study_key) is build_event:
                        del inflight[study_key]
                    build_event.set()
            assert built_study is not None
            return built_study, eval_lock, False

    def get_or_build_dc_via_study(
        self,
        study_key: str,
        builder: Callable[[], DcViaStudy],
    ) -> tuple[DcViaStudy, threading.Lock, bool]:
        return self._get_or_build_study(
            study_key,
            builder,
            cache=self.dc_via_studies,
            locks=self._dc_via_study_locks,
            inflight=self._dc_via_inflight,
            max_entries=6,
        )

    def get_or_build_return_study(
        self,
        study_key: str,
        builder: Callable[[], ReturnStudy],
    ) -> tuple[ReturnStudy, threading.Lock, bool]:
        return self._get_or_build_study(
            study_key,
            builder,
            cache=self.return_studies,
            locks=self._return_study_locks,
            inflight=self._return_inflight,
            max_entries=4,
        )

    def _clear_studies_locked(self) -> None:
        self._study_generation += 1
        self.dc_via_studies.clear()
        self._dc_via_study_locks.clear()
        for ev in self._dc_via_inflight.values():
            ev.set()
        self._dc_via_inflight.clear()
        self.return_studies.clear()
        self._return_study_locks.clear()
        for ev in self._return_inflight.values():
            ev.set()
        self._return_inflight.clear()

    def invalidate_intent_caches(self) -> None:
        """Clear intent-dependent rail solves, study caches, and port/mounting caches."""
        self.port_cache = GndPortCache()
        self.mountings = MountingCache()
        self.channels = ChannelCache()
        self.layout_review = LayoutCache()
        with self._rail_cache_lock:
            self.rail_solves.clear()
            self.last_bundles.clear()
            self.last_patches.clear()
            self.rail_scan_cache.clear()
            self.rp_violations_cache.clear()
            self.last_rp_crossings = []
            self.impedance_summary_cache.clear()
        with self.study_lock:
            self._clear_studies_locked()

    def clear_operators(self) -> int:
        self.port_cache = GndPortCache()
        self.mountings = MountingCache()
        self.channels = ChannelCache()
        self.layout_review = LayoutCache()
        with self._scene_lock:
            self._scene = None
            self._scene_raw_bytes.clear()
            self._scene_gzip_bytes.clear()
        with self._pins_lock:
            self._pins = self._parity_pins = self._live_pins = None
        # Drop references; any running solve still owns its immutable snapshot.
        with self._rail_cache_lock:
            self.rail_solves.clear()
            self.last_bundles.clear()
            self.last_patches.clear()
            self._net_layer_profiles = None
            self.rail_scan_cache.clear()
            self.rp_violations_cache.clear()
            self.last_rp_crossings = []
            self.impedance_summary_cache.clear()
        # Consistent lock order: study_lock -> stitch_lock -> _grid_lock.
        with self.study_lock, self.stitch_lock, self._grid_lock:
            self._clear_studies_locked()
            self.stitch_previews.clear()
            self.stitch_fields.clear()
            self._grid_generation += 1
            count = len(self.discretizations)
            self.discretizations.clear()
            for ev in self._grid_inflight.values():
                ev.set()
            self._grid_inflight.clear()
            return count


class BoardCache:
    """Thread-safe in-memory LRU cache of parsed boards keyed by SHA-256 token."""

    def __init__(self, max_entries: int = 8, max_saved_intents: int = 256) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        if max_saved_intents <= 0:
            raise ValueError("max_saved_intents must be positive.")
        self._inspect_locks: weakref.WeakValueDictionary[str, _KeyLock] = (
            weakref.WeakValueDictionary()
        )
        self._max_entries = int(max_entries)
        self._max_saved_intents = int(max_saved_intents)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, CachedBoardEntry] = OrderedDict()
        self._saved_intents: OrderedDict[
            tuple[str, str], tuple[PowerIntent, dict[str, dict[str, Any]], str | None]
        ] = OrderedDict()

    def inspect_lock(self, board_token: str) -> _KeyLock:
        """Serialize concurrent imports of one vault-scoped snapshot, never the whole LRU."""
        with self._lock:
            return self._inspect_locks.setdefault(board_token, _KeyLock())

    def remember_saved_intent(
        self,
        seed: str | None,
        intent: PowerIntent,
        extra_rail_fields: Mapping[str, Mapping[str, Any]] | None,
        intent_path: str | None,
    ) -> None:
        if not seed:
            return
        copied_extra = {str(k): dict(v) for k, v in (extra_rail_fields or {}).items()}
        key = (vault_key_fingerprint(), seed)
        with self._lock:
            self._saved_intents[key] = (
                intent,
                copied_extra,
                intent_path,
            )
            self._saved_intents.move_to_end(key)
            while len(self._saved_intents) > self._max_saved_intents:
                self._saved_intents.popitem(last=False)

    def get_saved_intent(
        self, seed: str | None
    ) -> tuple[PowerIntent, dict[str, dict[str, Any]], str | None] | None:
        if not seed:
            return None
        key = (vault_key_fingerprint(), seed)
        with self._lock:
            saved = self._saved_intents.get(key)
            if saved is None:
                return None
            self._saved_intents.move_to_end(key)
            return saved[0], {k: dict(v) for k, v in saved[1].items()}, saved[2]

    def get(self, token: str) -> CachedBoardEntry | None:
        with self._lock:
            entry = self._entries.get(token)
            if entry and entry.vault_fingerprint != vault_key_fingerprint():
                raise VaultAccessDeniedError()
            if entry is not None:
                entry.last_access = time.monotonic()
                self._entries.move_to_end(token)
            return entry

    def get_by_source_sha256(self, source_sha256: str) -> CachedBoardEntry | None:
        """Return a cached board matching exact ``source_sha256`` for the active vault."""
        if not source_sha256:
            return None
        owner = vault_key_fingerprint()
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry.vault_fingerprint != owner:
                    continue
                if (
                    entry.source_sha256 == source_sha256
                    or entry.managed_source_sha256 == source_sha256
                ):
                    entry.last_access = time.monotonic()
                    self._entries.move_to_end(entry.board_token)
                    return entry
            return None

    def latest(
        self,
        *,
        board_token: str | None = None,
        document_uuid: str | None = None,
        project_uuid: str | None = None,
    ) -> CachedBoardEntry | None:
        """Return the matching or most recently accessed cached board for this vault."""
        owner = vault_key_fingerprint()
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry.vault_fingerprint != owner:
                    continue
                if board_token and entry.board_token != board_token:
                    continue
                if document_uuid and entry.document_uuid != document_uuid:
                    continue
                if project_uuid and entry.project_uuid != project_uuid:
                    continue
                entry.last_access = time.monotonic()
                if board_token:
                    self._entries.move_to_end(board_token)
                return entry
            return None

    def workbench_entries(self):
        owner = vault_key_fingerprint()
        with self._lock:
            return [entry for entry in reversed(self._entries.values())
                    if entry.vault_fingerprint == owner and entry.last_inspect_payload]

    def put(self, entry: CachedBoardEntry) -> None:
        with self._lock:
            replaced = self._entries.get(entry.board_token)
            self._entries[entry.board_token] = entry
            self._entries.move_to_end(entry.board_token)
            if len(self._entries) > self._max_entries:
                _, replaced = self._entries.popitem(last=False)
        if replaced is not None and replaced is not entry:
            replaced.clear_operators()

    def clear(
        self,
        *,
        board_token: str | None = None,
        geometry_hash: str | None = None,
    ) -> int:
        with self._lock:
            removed = []
            for tok in list(self._entries):
                entry = self._entries[tok]
                if entry.vault_fingerprint != vault_key_fingerprint():
                    continue
                if (
                    (board_token is None and geometry_hash is None)
                    or tok == board_token
                    or (geometry_hash is not None and entry.geometry_hash == geometry_hash)
                ):
                    removed.append(self._entries.pop(tok))
            if board_token is None and geometry_hash is None:
                owner = vault_key_fingerprint()
                for key in list(self._saved_intents):
                    if key[0] == owner:
                        del self._saved_intents[key]
        for entry in removed:
            entry.clear_operators()
        return len(removed)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class _AuditCache:
    """Store only solver data, never Python objects, spatial indexes or executable pickles."""

    _namespace: str
    _capacity = 16

    def __init__(
        self,
        max_entries: int | None = None,
        *,
        cache_dir: Path | str | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        self._ttl = resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        self._cache = SolverDiskCache(
            self._namespace,
            max_entries=self._capacity if max_entries is None else max(1, int(max_entries)),
            cache_dir=cache_dir,
            ttl_seconds=self._ttl,
            schema_version=CACHE_SCHEMA_VERSION,
        )

    def clear(self, geometry_hash: str | None = None) -> int:
        return self._cache.clear(geometry_hash=geometry_hash)

    def flush(self, timeout: float = 10.0) -> bool:
        return self._cache.flush(timeout=timeout)

    def stats(self) -> dict[str, Any]:
        return self._cache.stats()

    def __len__(self) -> int:
        return self.stats()["entries"]


def _cache_points(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    """Restore typed coordinates/tuples from a JSON wire record without mutating the LRU."""
    return {**row, **{k: tuple(row[k]) for k in keys}}


def _restore_crossing(row: dict[str, Any]) -> BoardReturnPathCrossing:
    values = _cache_points(
        row, "start_mm", "end_mm", "suggested_stitching_via_mm", "reference_layers_checked"
    )
    values["kind"] = ReturnPathIssueKind(values["kind"])
    values["antipad_vias"] = tuple(AntipadVia(**v) for v in row.get("antipad_vias", ()))
    return BoardReturnPathCrossing(**values)


def _restore_trace(row: dict[str, Any]) -> ReturnPathCheckResult:
    splits = [
        SplitCrossing(**_cache_points(c, "start_mm", "end_mm", "suggested_stitching_via_mm"))
        for c in row["crossings"]
    ]
    return ReturnPathCheckResult(**{**row, "crossings": splits})


class _ReturnPathCache(_AuditCache):
    _namespace = "return_path"

    def get(self, geometry_hash: str) -> BoardReturnPathReport | None:
        data, _ = self._cache.get(geometry_hash)
        if data is None:
            return None
        try:
            return BoardReturnPathReport(
                board_name=data["board_name"],
                scanned_nets=data["scanned_nets"],
                screened_via_escapes=int(data.get("screened_via_escapes", 0)),
                trace_results=[_restore_trace(t) for t in data["trace_results"]],
                crossings=[_restore_crossing(c) for c in data["crossings"]],
                layer_transitions=[_restore_crossing(c) for c in data["layer_transitions"]],
                reference_layer_map={k: tuple(v) for k, v in data["reference_layer_map"].items()},
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def put(self, geometry_hash: str, report: BoardReturnPathReport) -> None:
        # via_audit is an InitVar: its live board/GEOS indexes are neither portable
        # nor needed by the report. Patch verification rebuilds those on demand.
        self._cache.put(
            geometry_hash, asdict(report), geometry_hash=geometry_hash.partition(":")[0]
        )


class _ImpedanceCache(_AuditCache):
    _namespace = "impedance"

    def get(self, geometry_hash: str) -> BoardImpedanceReport | None:
        data, _ = self._cache.get(geometry_hash)
        if data is None:
            return None
        try:
            data["single_ended_checks"] = [
                ImpedanceTraceCheck(**_cache_points(c, "worst_point_mm"))
                for c in data["single_ended_checks"]
            ]
            data["diff_pair_checks"] = [
                DiffPairCheck(**_cache_points(c, "worst_point_mm"))
                for c in data["diff_pair_checks"]
            ]
            return BoardImpedanceReport(**data)
        except (KeyError, TypeError, ValueError):
            return None

    def put(self, geometry_hash: str, report: BoardImpedanceReport) -> None:
        self._cache.put(
            geometry_hash, asdict(report), geometry_hash=geometry_hash.partition(":")[0]
        )


def _deferred_layout_audit_stub() -> dict[str, Any]:
    return {
        "finding_count": 0,
        "findings": [],
        "omitted": 0,
        "decoupling_loops": [],
        "loops_omitted": 0,
        "skipped": {},
        "checked": {},
        "deferred": True,
    }


class _LayoutAuditCache(_AuditCache):
    _namespace = "layout_audit"
    _capacity = 32

    @staticmethod
    def _key(geometry_hash: str, layout_input_hash: str, overrides_fp: str) -> str:
        return canonical_json_fingerprint([geometry_hash, layout_input_hash, overrides_fp])

    def get(
        self,
        geometry_hash: str,
        layout_input_hash: str,
        overrides_fp: str = "",
    ) -> dict[str, Any] | None:
        data, _ = self._cache.get(self._key(geometry_hash, layout_input_hash, overrides_fp))
        return data

    def put(
        self,
        geometry_hash: str,
        layout_input_hash: str,
        overrides_fp: str,
        report: dict[str, Any],
    ) -> None:
        self._cache.put(
            self._key(geometry_hash, layout_input_hash, overrides_fp),
            report,
            geometry_hash=geometry_hash,
        )


_ANALYSIS_DISK_COND = threading.Condition()


_ANALYSIS_DISK_QUEUE: queue.Queue[
    tuple[Path, Path, str, dict[str, Any], bytes, AnalysisCache] | None
] = queue.Queue()


_ANALYSIS_DISK_INFLIGHT: dict[Path, int] = {}
_ANALYSIS_DISK_PENDING_PATHS: dict[Path, int] = {}


_ANALYSIS_DISK_THREAD: threading.Thread | None = None


def _replace_encrypted_cache(path: Path, sealed: bytes) -> None:
    tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_bytes(sealed)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _write_analysis_disk_file(
    disk_path: Path,
    cache_key: str,
    entry: dict[str, Any],
    vault_key: bytes,
) -> bool:
    try:
        index = seal_bytes(
            vault_key,
            cache_key.encode().ljust(64),
            aad=disk_path.stem.encode(),
            context=b"cache-index",
        )
        data = seal_bytes(
            vault_key,
            _fast_dumps_canonical(entry).encode(),
            aad=cache_key.encode(),
            context=b"analysis-cache",
        )
        _replace_encrypted_cache(disk_path, index + data)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _analysis_disk_worker_loop() -> None:
    while True:
        item = _ANALYSIS_DISK_QUEUE.get()
        if item is None:
            return
        dir_key, disk_path, cache_key, entry, vault_key, cache_obj = item
        path_key = dir_key / disk_path.name
        try:
            with contextlib.suppress(Exception), vault_key_scope(vault_key):
                if cache_obj._write_disk_file(disk_path, cache_key, entry, vault_key):
                    with cache_obj._disk_prune_lock:
                        cache_obj._prune_disk_locked()
        finally:
            with _ANALYSIS_DISK_COND:
                rem = _ANALYSIS_DISK_INFLIGHT.get(dir_key, 1) - 1
                if rem <= 0:
                    _ANALYSIS_DISK_INFLIGHT.pop(dir_key, None)
                else:
                    _ANALYSIS_DISK_INFLIGHT[dir_key] = rem
                prem = _ANALYSIS_DISK_PENDING_PATHS.get(path_key, 1) - 1
                if prem <= 0:
                    _ANALYSIS_DISK_PENDING_PATHS.pop(path_key, None)
                else:
                    _ANALYSIS_DISK_PENDING_PATHS[path_key] = prem
                _ANALYSIS_DISK_COND.notify_all()


def _enqueue_analysis_disk_write(
    cache_obj: AnalysisCache,
    disk_path: Path,
    cache_key: str,
    entry: dict[str, Any],
    vault_key: bytes,
) -> None:
    global _ANALYSIS_DISK_THREAD
    with contextlib.suppress(OSError):
        dir_key = disk_path.parent.resolve()
        path_key = dir_key / disk_path.name
        with _ANALYSIS_DISK_COND:
            if _ANALYSIS_DISK_THREAD is None or not _ANALYSIS_DISK_THREAD.is_alive():
                thread = threading.Thread(
                    target=_analysis_disk_worker_loop,
                    name="eprjphys-analysis-disk-writer",
                    daemon=True,
                )
                try:
                    thread.start()
                except RuntimeError:
                    return
                _ANALYSIS_DISK_THREAD = thread
            _ANALYSIS_DISK_INFLIGHT[dir_key] = _ANALYSIS_DISK_INFLIGHT.get(dir_key, 0) + 1
            _ANALYSIS_DISK_PENDING_PATHS[path_key] = (
                _ANALYSIS_DISK_PENDING_PATHS.get(path_key, 0) + 1
            )
        _ANALYSIS_DISK_QUEUE.put((dir_key, disk_path, cache_key, entry, vault_key, cache_obj))


def _wait_for_analysis_disk_path(disk_path: Path, timeout: float = 10.0) -> bool:
    with contextlib.suppress(OSError):
        path_key = disk_path.parent.resolve() / disk_path.name
        with _ANALYSIS_DISK_COND:
            if not _ANALYSIS_DISK_PENDING_PATHS.get(path_key):
                return True
            deadline = time.monotonic() + max(0.0, timeout)
            while _ANALYSIS_DISK_PENDING_PATHS.get(path_key, 0) > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                check_solver_cancelled()
                _ANALYSIS_DISK_COND.wait(timeout=min(rem, 0.05))
    return True


def _flush_analysis_disk_writes(cache_dir: Path | None = None, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    dir_key: Path | None = None
    if cache_dir is not None:
        with contextlib.suppress(OSError):
            dir_key = cache_dir.resolve()
    with _ANALYSIS_DISK_COND:
        while True:
            busy = (
                bool(_ANALYSIS_DISK_INFLIGHT)
                if dir_key is None
                else (_ANALYSIS_DISK_INFLIGHT.get(dir_key, 0) > 0)
            )
            if not busy:
                return True
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _ANALYSIS_DISK_COND.wait(timeout=rem)


class AnalysisCache:
    """Thread-safe two-tier solver result cache. A hit never renews the original TTL."""

    _write_disk_file = staticmethod(_write_analysis_disk_file)

    def __init__(
        self,
        *,
        max_entries: int = 32,
        cache_dir: Path | str | None = None,
        max_disk_entries: int = 64,
        ttl_seconds: float | None = None,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._ttl = resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        if not math.isfinite(self._ttl) or self._ttl < 0:
            raise ValueError("ttl_seconds must be finite and non-negative.")
        self._max_disk_entries = max(1, int(max_disk_entries))
        self._cache_dir: Path | None = Path(cache_dir) if cache_dir is not None else None
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._mutation_lock = threading.Lock()
        self._disk_prune_lock = threading.Lock()
        self._clear_generation: int = 0
        self._hits: int = 0
        self._misses: int = 0
        self._memory_hits: int = 0
        self._disk_hits: int = 0

        if self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                with self._disk_prune_lock:
                    self._prune_disk_locked()
            except OSError:
                self._cache_dir = None

    @staticmethod
    def _is_safe_key(cache_key: str) -> bool:
        return 0 < len(cache_key) <= 64 and all(ch in "0123456789abcdef" for ch in cache_key)

    def _disk_path(self, cache_key: str) -> Path | None:
        if self._cache_dir is None or not self._is_safe_key(cache_key):
            return None
        return self._cache_dir / (blind_cache_id(current_vault_key(), cache_key) + ".enc")

    def _owns_path(self, path: Path) -> bool:
        # Local and remote listeners may share the same directory, but not a TTL.
        try:
            with path.open("rb") as stream:
                open_bytes(
                    current_vault_key(),
                    stream.read(124),
                    aad=path.stem.encode(),
                    context=b"cache-index",
                )
            return True
        except (OSError, ValueError):
            return False

    def _prune_disk_locked(self) -> None:
        if self._cache_dir is None or not self._ttl:
            return
        try:
            enc_entries: list[tuple[float, Path]] = []
            with os.scandir(self._cache_dir) as it:
                for de in it:
                    name = de.name
                    if name.endswith(".json"):
                        stem = name[:-5]
                        if re.fullmatch(r"[0-9a-f]{64}", stem):
                            with contextlib.suppress(OSError):
                                Path(de.path).unlink(missing_ok=True)
                    elif name.endswith(".enc"):
                        stem = name[:-4]
                        if re.fullmatch(r"[0-9a-f]{64}", stem):
                            with contextlib.suppress(OSError):
                                enc_entries.append((de.stat().st_mtime, Path(de.path)))
            enc_entries.sort(key=lambda item: item[0])
            cutoff = time.time() - self._ttl
            if len(enc_entries) <= self._max_disk_entries:
                enc_entries = [(mt, p) for mt, p in enc_entries if mt <= cutoff]
            owned = [(mt, p) for mt, p in enc_entries if self._owns_path(p)]
            excess = len(owned) - self._max_disk_entries
            for i, (mt, old_file) in enumerate(owned):
                if i >= excess and mt > cutoff:
                    break
                old_file.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _read_disk(path: Path, expected: str | None = None) -> dict[str, Any]:
        # A separately sealed logical key lets selective clear authenticate the
        # payload after a restart without persisting an unblinded index.
        # Index contains a padded 64-character digest plus the EPV1 overhead.
        data = path.read_bytes()
        key = current_vault_key()
        logical = (
            open_bytes(key, data[:124], aad=path.stem.encode(), context=b"cache-index")
            .decode()
            .rstrip()
        )
        if expected is not None and expected != logical:
            raise VaultDecryptionError("Wrong cache entry")
        return json.loads(
            open_bytes(key, data[124:], aad=logical.encode(), context=b"analysis-cache")
        )

    def _remember(self, key: str, timestamp: float, entry: dict[str, Any]) -> None:
        self._entries[key] = (timestamp, entry)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def _get_memory(self, scoped: str) -> dict[str, Any] | None:
        record = self._entries.get(scoped)
        if record is None:
            return None
        if time.time() - record[0] >= self._ttl:
            del self._entries[scoped]
            return None
        self._entries.move_to_end(scoped)
        self._hits += 1
        self._memory_hits += 1
        return record[1]

    def get(self, cache_key: str, *, record_miss: bool = True) -> tuple[dict[str, Any] | None, str]:
        scoped = vault_key_fingerprint() + ":" + cache_key
        with self._lock:
            entry = self._get_memory(scoped)
            if entry is not None:
                return entry, "memory"
            clear_gen = self._clear_generation

        disk_path = self._disk_path(cache_key) if self._ttl else None
        if disk_path is not None:
            _wait_for_analysis_disk_path(disk_path)
            with self._lock:
                entry = self._get_memory(scoped)
                if entry is not None:
                    return entry, "memory"
                clear_gen = self._clear_generation

            # Read, decrypt, and decode disk entries outside self._lock so
            # concurrent memory hits and stats are never stalled by I/O.
            if disk_path.is_file():
                try:
                    mtime = disk_path.stat().st_mtime
                    if time.time() - mtime >= self._ttl:
                        raise ValueError("Expired cache entry")
                    loaded = self._read_disk(disk_path, cache_key)
                    if (
                        isinstance(loaded, dict)
                        and loaded.get("schema_version") == CACHE_SCHEMA_VERSION
                        and loaded.get("cache_key") == cache_key
                        and isinstance(loaded.get("payload"), dict)
                    ):
                        born = min(mtime, float(loaded.get("cached_ts", mtime)))
                        if time.time() - born >= self._ttl:
                            raise ValueError("Expired cache entry")
                        with self._lock:
                            if self._clear_generation == clear_gen:
                                self._remember(scoped, born, loaded)
                            self._hits += 1
                            self._disk_hits += 1
                        return loaded, "disk"
                except (OSError, ValueError, KeyError, TypeError):
                    with contextlib.suppress(OSError):
                        disk_path.unlink(missing_ok=True)

        if record_miss:
            with self._lock:
                self._misses += 1
        return None, "computed"

    def put(self, cache_key: str, entry: dict[str, Any]) -> None:
        if not self._ttl:
            return
        scoped = vault_key_fingerprint() + ":" + cache_key
        # Phase 1 is safe to persist: skip_board_audits participates in the cache key.
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        perf = payload.get("performance_mode")
        if isinstance(perf, Mapping):
            perf = perf.get("active") or perf.get("enabled")
        heatmaps = payload.get("heatmaps")
        async_disk = bool(perf) or (isinstance(heatmaps, Sequence) and len(heatmaps) >= 6)
        with self._mutation_lock:
            with self._lock:
                self._clear_generation += 1
                self._remember(scoped, float(entry.get("cached_ts", time.time())), entry)
                disk_path = self._disk_path(cache_key)
            if disk_path is not None:
                key = current_vault_key()
                if async_disk:
                    _enqueue_analysis_disk_write(self, disk_path, cache_key, entry, key)
                elif self._write_disk_file(disk_path, cache_key, entry, key):
                    with self._disk_prune_lock:
                        self._prune_disk_locked()

    def flush(self, timeout: float = 10.0) -> bool:
        return self._cache_dir is None or _flush_analysis_disk_writes(self._cache_dir, timeout)

    def clear(
        self,
        *,
        geometry_hash: str | None = None,
        board_token: str | None = None,
    ) -> int:
        with self._mutation_lock:
            # Do not allow a queued Phase 1 write to resurrect a cleared result.
            while not self.flush():
                with _ANALYSIS_DISK_COND:
                    if _ANALYSIS_DISK_THREAD is None or not _ANALYSIS_DISK_THREAD.is_alive():
                        break
            return self._clear_after_flush(geometry_hash, board_token)

    def _clear_after_flush(self, geometry_hash: str | None, board_token: str | None) -> int:
        def matches(item):
            return (
                (geometry_hash is None and board_token is None)
                or (geometry_hash is not None and item.get("geometry_hash") == geometry_hash)
                or (board_token is not None and item.get("board_token") == board_token)
            )

        removed = set()
        prefix = vault_key_fingerprint() + ":"
        with self._lock:
            self._clear_generation += 1
            for key, (_, item) in list(self._entries.items()):
                if key.startswith(prefix) and matches(item):
                    del self._entries[key]
                    removed.add(key[len(prefix) :])
        if self._cache_dir is not None:
            with self._disk_prune_lock:
                self._prune_disk_locked()
            for path in self._cache_dir.glob("*.enc"):
                try:
                    item = self._read_disk(path)
                    if matches(item):
                        path.unlink(missing_ok=True)
                        removed.add(item["cache_key"])
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        return len(removed)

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


try:
    from eprjphys.orchestration.solver_disk_cache import (
        SolverDiskCache,
        resolve_cache_ttl_seconds,
    )
except ModuleNotFoundError as exc:
    if exc.name != "eprjphys.orchestration.solver_disk_cache":
        raise

    def resolve_cache_ttl_seconds(
        is_loopback: bool, env_name: str = "EPRJPHYS_CACHE_TTL_HOURS"
    ) -> float:
        with contextlib.suppress(ValueError):
            seconds = float(os.getenv(env_name, "")) * 3600
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        return (720.0 if is_loopback else 24.0) * 3600

    class SolverDiskCache(AnalysisCache):
        """Compatibility adapter reusing the bridge LRU, expiry, atomic writer and clear."""

        def __init__(
            self,
            namespace: str,
            *,
            max_entries: int = 32,
            cache_dir=None,
            max_disk_entries: int = 64,
            ttl_seconds=None,
            schema_version=1,
        ) -> None:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
                raise ValueError("Invalid cache namespace.")
            self._schema = schema_version
            self._domain = json.dumps([namespace, schema_version], separators=(",", ":"))
            super().__init__(
                max_entries=max_entries,
                cache_dir=Path(cache_dir) / namespace if cache_dir is not None else None,
                max_disk_entries=max_disk_entries,
                ttl_seconds=ttl_seconds,
            )

        def _prefix(self) -> str:
            return blind_cache_id(current_vault_key(), "solver-cache:" + self._domain)[:24]

        def _owns_path(self, path: Path) -> bool:
            return path.stem.startswith(self._prefix())

        def _disk_path(self, cache_key: str) -> Path | None:
            if self._cache_dir is None:
                return None
            suffix = blind_cache_id(current_vault_key(), self._domain + ":" + cache_key)[:40]
            return self._cache_dir / (self._prefix() + suffix + ".enc")

        def _write_disk_file(self, path, cache_key, entry, vault_key) -> bool:
            stored = {
                "cache_key": cache_key,
                "schema_version": self._schema,
                "geometry_hash": entry["geometry_hash"],
                "board_token": entry["board_token"],
                "created_at": entry["cached_ts"],
                "entry": entry["payload"],
            }
            try:
                _replace_encrypted_cache(
                    path,
                    seal_bytes(
                        vault_key,
                        _fast_dumps_canonical(stored).encode(),
                        aad=path.stem.encode(),
                        context=b"solver-disk-cache/v1",
                    ),
                )
                return True
            except (OSError, ValueError, TypeError):
                return False

        def _read_disk(self, path: Path, expected: str | None = None) -> dict[str, Any]:
            data = json.loads(
                open_bytes(
                    current_vault_key(),
                    path.read_bytes(),
                    aad=path.stem.encode(),
                    context=b"solver-disk-cache/v1",
                )
            )
            if (
                not isinstance(data, dict)
                or data["schema_version"] != self._schema
                or (expected is not None and data["cache_key"] != expected)
                or path != self._disk_path(data["cache_key"])
            ):
                raise VaultDecryptionError("Wrong solver cache entry")
            return {
                "schema_version": CACHE_SCHEMA_VERSION,
                "cache_key": data["cache_key"],
                "geometry_hash": data["geometry_hash"],
                "board_token": data["board_token"],
                "cached_ts": data["created_at"],
                "payload": data["entry"],
            }

        def get(self, cache_key, *, record_miss=True):
            record, source = super().get(cache_key, record_miss=record_miss)
            return (copy.deepcopy(record["payload"]) if record is not None else None), source

        def put(self, cache_key, entry, *, geometry_hash=None, board_token=None):
            super().put(
                cache_key,
                {
                    "cache_key": cache_key,
                    "schema_version": CACHE_SCHEMA_VERSION,
                    "geometry_hash": geometry_hash or entry.get("geometry_hash"),
                    "board_token": board_token or entry.get("board_token"),
                    "payload": copy.deepcopy(entry),
                    "cached_ts": time.time(),
                },
            )
