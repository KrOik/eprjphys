"""Board loading, geometry identity and the bounded geometry cache."""

from __future__ import annotations

import contextlib
import hashlib
import math
import pickle
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.adapters import load_board
from eprjphys.core.board_memo import memoized_board_value
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import signal_pin_roles
from eprjphys.orchestration.common import _q0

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
    return memoized_board_value(board, _geometry_digest)


def _geometry_digest(board: BoardGeometry) -> str:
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
            _iq(layer.tcr_per_c, 1_000_000_000.0) if layer.tcr_per_c is not None else None,
            _iq(layer.coverage, 1_000_000.0) if layer.coverage != 1.0 else None,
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
            v.hole_type if v.hole_type != "through" else None,
            _iq(v.fill_sigma_s_per_m, 1_000.0) if v.fill_sigma_s_per_m else None,
            _iq(v.fill_k_w_per_mk, 1_000_000.0) if v.fill_k_w_per_mk else None,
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
            (
                (_iq(t.arc_mid_mm[0], 100_000.0), _iq(t.arc_mid_mm[1], 100_000.0))
                if t.arc_mid_mm is not None
                else None
            ),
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
    return _revision_digest(memoized_board_value(board, _revision_parts))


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


def _invalidation_targets(board_path: Path | str) -> set[str]:
    """Return resolved cache key path(s) matching `_path_signature` for `board_path`."""
    resolved = Path(board_path).resolve()
    targets = {str(resolved)}
    if resolved.suffix.lower() == ".eprj3":
        targets.add(str(resolved.parent))
    return targets


class _KeyedLocks:
    """One lock per key, dropped as soon as nobody holds or waits for it."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[Hashable, tuple[threading.Lock, int]] = {}

    @contextlib.contextmanager
    def hold(self, key: Hashable) -> Iterator[None]:
        with self._guard:
            lock, users = self._locks.get(key) or (threading.Lock(), 0)
            self._locks[key] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                lock, users = self._locks[key]
                if users == 1:
                    del self._locks[key]
                else:
                    self._locks[key] = (lock, users - 1)


def _board_weight_bytes(board: BoardGeometry) -> int:
    """Approximate retained size: about 112 bytes per vertex and 500 per primitive."""
    points = sum(len(p.exterior_mm) + sum(map(len, p.holes_mm)) for p in board.polygons)
    points += sum(len(p.exterior_mm) for p in board.pours)
    points += sum(
        len(poly.exterior_mm) + sum(map(len, poly.holes_mm))
        for pad in board.pads
        for poly in pad.copper_polygons
    )
    primitives = sum(
        map(len, (board.polygons, board.traces, board.vias, board.pads, board.components))
    )
    return 112 * points + 500 * primitives


class BoardGeometryCache:
    """Thread-safe LRU cache of parsed `BoardGeometry` keyed by path + mtime/size signature.

    Both the entry count and the approximate retained size are bounded, so a session that
    walks through several large boards releases the older ones. The newest board always stays.
    """

    def __init__(self, max_entries: int = 16, max_weight_bytes: int = 256 * 1024 * 1024) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._max_weight = int(max_weight_bytes)
        self._lock = threading.Lock()
        self._loading = _KeyedLocks()
        self._entries: OrderedDict[
            tuple[str, int | str, int, int, str, int | None], tuple[BoardGeometry, int]
        ] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def _lookup(
        self, sig: tuple[str, int | str, int, int, str, int | None]
    ) -> BoardGeometry | None:
        with self._lock:
            cached = self._entries.get(sig)
            if cached is None:
                return None
            self._entries.move_to_end(sig)
            self._hits += 1
            return cached[0]

    def get_or_load(
        self,
        board_path: Path | str,
        *,
        force_refresh: bool = False,
        pcb_index: int | None = None,
    ) -> BoardGeometry:
        path = Path(board_path)
        from eprjphys.core.vault_crypto import vault_key_fingerprint

        sig = (*_path_signature(path), vault_key_fingerprint(), pcb_index)
        if not force_refresh and (board := self._lookup(sig)) is not None:
            return board

        # Requests that arrive while a board is being parsed wait for that one parse.
        with self._loading.hold(sig):
            if not force_refresh and (board := self._lookup(sig)) is not None:
                return board
            board = (
                load_board(path, pcb_index=pcb_index)
                if pcb_index is not None
                else load_board(path)
            )
            weight = _board_weight_bytes(board)
            with self._lock:
                self._misses += 1
                # Evict stale signatures for the same resolved path (keeping other pcb_index
                # entries when the underlying file signature is unchanged).
                resolved_str = sig[0]
                for old_key in [
                    k
                    for k in self._entries
                    if k[0] == resolved_str
                    and (k[-1] == pcb_index or k[:4] != sig[:4])
                    and k != sig
                ]:
                    del self._entries[old_key]
                self._entries[sig] = (board, weight)
                self._entries.move_to_end(sig)
                total = sum(w for _, w in self._entries.values())
                while len(self._entries) > 1 and (
                    len(self._entries) > self._max_entries or total > self._max_weight
                ):
                    total -= self._entries.popitem(last=False)[1][1]
        return board

    def invalidate(self, board_path: Path | str | None = None) -> int:
        with self._lock:
            if board_path is None:
                n = len(self._entries)
                self._entries.clear()
                return n
            targets = _invalidation_targets(board_path)
            removed = 0
            for key in [k for k in self._entries if k[0] in targets]:
                del self._entries[key]
                removed += 1
            return removed

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "max_entries": self._max_entries,
                "weight_bytes": sum(w for _, w in self._entries.values()),
                "max_weight_bytes": self._max_weight,
                "hits": self._hits,
                "misses": self._misses,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _draft_identity(board):
    # A fresh token per complete, mutation-checked board state.
    return object()


class _DraftCache:
    """Reuse a drafted `PowerIntent` while the board content and its project file are unchanged.

    Drafting matches every part against the component catalogue and reads the schematic, which
    takes far longer than one DC solve on a large board. The key covers the complete board, so
    an edited copy never sees another board's draft. Each caller gets its own copy.
    """

    def __init__(self, max_entries: int = 4) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._drafting = _KeyedLocks()
        self._entries: OrderedDict[tuple[Any, ...], bytes] = OrderedDict()

    def _key(self, board: BoardGeometry, path: Path | None, draft: Any) -> tuple[Any, ...] | None:
        from eprjphys.core.vault_crypto import vault_key_fingerprint

        try:
            source = _path_signature(path) if path is not None else ("",)
            token = memoized_board_value(board, _draft_identity)
        except (OSError, pickle.PicklingError, TypeError, AttributeError):
            return None
        return (*source, vault_key_fingerprint(), token, draft)

    def _lookup(self, key: tuple[Any, ...]) -> Any | None:
        with self._lock:
            raw = self._entries.get(key)
            if raw is not None:
                self._entries.move_to_end(key)
        return None if raw is None else pickle.loads(raw)

    def get_or_draft(
        self, board: BoardGeometry, path: Path | None, draft: Callable[..., Any]
    ) -> Any:
        key = self._key(board, path, draft)
        if key is None:
            return draft(board, path)
        if (hit := self._lookup(key)) is not None:
            return hit
        with self._drafting.hold(key):
            if (hit := self._lookup(key)) is not None:
                return hit
            intent = draft(board, path)
            with contextlib.suppress(pickle.PicklingError, TypeError, AttributeError):
                raw = pickle.dumps(intent, protocol=5)
                with self._lock:
                    self._entries[key] = raw
                    while len(self._entries) > self._max_entries:
                        self._entries.popitem(last=False)
            return intent

    def invalidate(self, board_path: Path | str | None = None) -> None:
        with self._lock:
            if board_path is None:
                self._entries.clear()
                return
            targets = _invalidation_targets(board_path)
            for key in [k for k in self._entries if k[0] in targets]:
                del self._entries[key]


_BOARD_GEOMETRY_CACHE = BoardGeometryCache(max_entries=16)
_INTENT_DRAFT_CACHE = _DraftCache()


def get_board_cache() -> BoardGeometryCache:
    return _BOARD_GEOMETRY_CACHE


def load_board_cached(
    board_path: Path | str,
    *,
    force_refresh: bool = False,
    pcb_index: int | None = None,
) -> BoardGeometry:
    """Load `BoardGeometry` using the process-wide path/mtime-keyed cache."""
    t0_ns = time.perf_counter_ns()
    p = Path(board_path)
    raw_ext = p.suffix.lower().lstrip(".") if p.suffix else ("dir" if p.is_dir() else "unknown")
    safe_fmt = raw_ext if raw_ext in {
        "epro2", "eprj3", "eprj", "epcb2", "epcb", "kicad_pcb", "json", "dir"
    } else "other"
    if force_refresh:
        _INTENT_DRAFT_CACHE.invalidate(p)
    try:
        board = _BOARD_GEOMETRY_CACHE.get_or_load(
            board_path, force_refresh=force_refresh, pcb_index=pcb_index
        )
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
    _INTENT_DRAFT_CACHE.invalidate(board_path)
    return _BOARD_GEOMETRY_CACHE.invalidate(board_path)


def _ensure_board(
    board_or_path: BoardGeometry | Path | str,
    *,
    force_refresh: bool = False,
    pcb_index: int | None = None,
) -> BoardGeometry:
    if isinstance(board_or_path, BoardGeometry):
        return board_or_path
    return load_board_cached(board_or_path, force_refresh=force_refresh, pcb_index=pcb_index)


def resolve_epcb2_file(board_path: Path) -> Path | None:
    if board_path.is_file() and board_path.suffix.lower() == ".epcb2":
        return board_path
    if board_path.is_dir():
        matches = sorted(board_path.rglob("*.epcb2"))
        if matches:
            return matches[0]
    return None
