"""Bounded read-only query cache. Its freshness keys never enter model responses."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable
from functools import lru_cache, wraps
from pathlib import Path

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_schematic import (
    board_pins as _board_pins,
)
from eprjphys.adapters.jlc_schematic import (
    compute_pcb_parity as _compute_pcb_parity,
)
from eprjphys.adapters.jlc_schematic import (
    extract_project_pinout,
)
from eprjphys.adapters.pcb_documents import load_document, pcb_documents
from eprjphys.core.json_snapshot import JsonSnapshot, encode_json
from eprjphys.core.pinout import build_project_pin_netlist
from eprjphys.core.pinout_index import PinoutIndex
from eprjphys.core.topology import (
    DEFAULT_DECAP_PROXIMITY_MM,
    extract_board_topology,
    validate_decap_proximity_mm,
)

_KICAD = (".kicad_pcb", ".kicad_pro", ".kicad_sch")
_PROJECT_FILES = {
    ".epru",
    ".epcb2",
    ".efoo2",
    ".edev2",
    ".esch2",
    ".esch",
    ".esym",
    ".esym2",
    ".einst2",
    ".eprj3",
    *_KICAD,
}
_MAX_REPLIES = 12
_MAX_REPLY_BYTES = 512 * 1024
_MAX_SAVED_BYTES = 1536 * 1024
_MAX_DC_PORTS = 256
_MAX_PORT_BYTES = 256 * 1024
_MAX_FILE_STAMPS = 128
_COUNTERS = Counter()
_STATS_LOCK = threading.Lock()
_FILE_STAMP_LOCK = threading.Lock()
_FILE_STAMPS: OrderedDict[tuple[str, str], tuple[tuple, bytes]] = OrderedDict()


def _count(key):
    with _STATS_LOCK:
        _COUNTERS[key] += 1


def _is_windows() -> bool:
    return os.name == "nt"


def _file_stamp_meta(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if _is_windows():
        from eprjphys.core.vault_crypto import MAGIC_EPV1, NONCE_LEN, TAG_LEN

        header_len = len(MAGIC_EPV1) + NONCE_LEN + TAG_LEN
        if st.st_size < header_len:
            return None
        try:
            with path.open("rb") as stream:
                header = stream.read(header_len)
        except OSError:
            return None
        if len(header) != header_len or not header.startswith(MAGIC_EPV1):
            return None
        return (st.st_size, st.st_mtime_ns, header)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _file_digest(path: Path, key_fingerprint: str) -> bytes:
    from eprjphys.vcs.archive import compute_file_sha256

    cache_key = (os.path.realpath(path), key_fingerprint)
    meta = _file_stamp_meta(path)
    if meta is not None:
        with _FILE_STAMP_LOCK:
            cached = _FILE_STAMPS.get(cache_key)
            if cached is not None and cached[0] == meta:
                _FILE_STAMPS.move_to_end(cache_key)
                return cached[1]
    try:
        # Authenticate EPV1 and monitor its content, never its randomized envelope.
        digest = bytes.fromhex(compute_file_sha256(path))
    except Exception:
        with _FILE_STAMP_LOCK:
            _FILE_STAMPS.pop(cache_key, None)
        raise
    if meta is not None and _file_stamp_meta(path) == meta:
        with _FILE_STAMP_LOCK:
            _FILE_STAMPS[cache_key] = (meta, digest)
            _FILE_STAMPS.move_to_end(cache_key)
            while len(_FILE_STAMPS) > _MAX_FILE_STAMPS:
                _FILE_STAMPS.popitem(last=False)
    return digest


def _source_stamp(path: Path) -> bytes:
    """Cover every file the board and pinout readers can consume, even with preserved mtimes."""
    if path.is_dir():
        sources = sorted(
            f
            for f in path.rglob("*")
            if f.is_file()
            and (f.suffix.lower() in _PROJECT_FILES or f.name.lower() == "project.json")
        )
    elif path.suffix.lower() in _KICAD and path.is_file():
        sources = [path.with_suffix(ext) for ext in _KICAD if path.with_suffix(ext).is_file()]
    else:
        sources = [path]
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    fingerprint = vault_key_fingerprint()
    stamp = hashlib.sha256(fingerprint.encode())
    for part in sources:
        stamp.update(str(part).encode("utf8"))
        stamp.update(b"\x00")
        stamp.update(_file_digest(part, fingerprint))
    return stamp.digest()


def _snapshot_property(load):
    """Build each lazy object just once, including on concurrent requests in Python 3.12+."""

    @property
    @wraps(load)
    def get(self):
        with self._lock:
            if load not in self._objects:
                self._objects[load] = load(self)
            return self._objects[load]

    return get


class Project:
    """A lazy snapshot. Only readers own these objects, never the write/patch path."""

    def __init__(self, path: Path, stamp: bytes, pcb_index: int | None = None):
        self.path = path
        self.stamp = stamp
        self.pcb_index = pcb_index
        self._lock = threading.RLock()
        self._objects: dict[Callable, object] = {}
        self._measure_lock = threading.RLock()
        self._replies: OrderedDict[tuple, JsonSnapshot] = OrderedDict()
        self._saved_bytes = 0
        self._dc_ports: OrderedDict[bytes, bytes] = OrderedDict()
        self._port_bytes = 0
        self._pinouts: dict[bool, PinoutIndex] = {}
        self._topology = None

    def confirm_current(self):
        """Fail if any input changed while a consumer was analyzing this snapshot."""
        if self.stamp != _source_stamp(self.path):
            raise ValueError("Project changed while reading. Retry with board_path.")

    @property
    def documents(self):
        return _documents(self.path, self.stamp)

    def select(self, pcb_index):
        if pcb_index is None:
            return self
        selected = _selector(self.path, self.stamp, pcb_index)
        if self.pcb_index and self.pcb_index != pcb_index:
            raise ValueError("The selected board_ref is bound to another PCB.")
        if selected == self.pcb_index:
            return self
        return _snapshot(self.path, self.stamp, selected)

    def require_single(self, option="pcb_index"):
        if self.pcb_index is None and len(self.documents) > 1:
            raise ValueError(
                f"Multiple PCB documents. Use board neighborhood view=boards, then set {option}."
            )

    @property
    def scope(self):
        return {"pcb_index": self.pcb_index} if self.pcb_index is not None else {}

    @property
    def handle_revision(self):
        if self.pcb_index is None:
            return self.revision
        # Ordinals are scoped to this archive. Reordering even identical layouts
        # invalidates their continuation handles.
        return hashlib.sha256(self.stamp + str(self.pcb_index).encode()).hexdigest()

    @_snapshot_property
    def board(self):
        if self.pcb_index is not None:
            board = load_document(self.path, self.documents[self.pcb_index - 1])
        else:
            board = load_board(self.path)
        self.confirm_current()
        return board

    @_snapshot_property
    def revision(self):
        from eprjphys.pipeline import compute_board_revision_fingerprint

        if self.path.suffix.lower() in {".esch2", ".kicad_sch"}:
            from eprjphys.vcs.archive import compute_file_sha256

            value = compute_file_sha256(self.path)
            self.confirm_current()
            return value
        try:
            board = self.board
        except (ValueError, FileNotFoundError):
            self.confirm_current()
            return self.stamp.hex()
        return compute_board_revision_fingerprint(board)

    @_snapshot_property
    def pads(self):
        from eprjphys.solvers.placement_scene import NeighborhoodIndex

        return NeighborhoodIndex(self.board)

    @_snapshot_property
    def directory(self):
        from eprjphys.solvers.board_index import BoardIndex

        return BoardIndex(self.pads)

    def _pinout_board(self):
        if self.path.suffix.lower() not in {".json", ".esch2", ".esch", ".kicad_sch"}:
            try:
                return self.board
            except (ValueError, FileNotFoundError):
                # Some archives contain sheets only.
                pass
        return None

    def pinout(self, parity: bool = True) -> PinoutIndex:
        with self._lock:
            # A sheet may repeat designators from other boards. Without a verified
            # mapping, a scoped index contains the selected PCB's pad records only.
            documents = self.documents
            multi = len(documents) > 1
            if multi:
                parity = False
            if not self._pinouts:
                page_pins = []
                if self.pcb_index is not None:
                    netlist = build_project_pin_netlist(
                        _board_pins(self.board),
                        project_name=self.board.name,
                        source_kind="selected_pcb",
                    )
                else:
                    netlist = extract_project_pinout(
                        self.path,
                        include_pcb_parity=False,
                        board_loader=(lambda: None) if multi else self._pinout_board,
                        # A single PCB can coexist with orphaned variants using
                        # identical page names and designators. Discovery already
                        # read its owner; no board load is needed for sheet queries.
                        schematic_board=(documents[0].board_id or None)
                        if len(documents) == 1
                        else None,
                        page_pins=page_pins,
                    )
                self.confirm_current()
                self._pinouts[False] = PinoutIndex(netlist, page_pins=page_pins)
                if multi:
                    self._pinouts[False].digest.update(
                        pcb_count=len(self.documents),
                        **self.scope,
                    )
            if parity not in self._pinouts:
                index = self._pinouts[False]
                if index.netlist.source_kind == "jlc_epro2_schematic":
                    board = self._pinout_board()
                    if board is not None and (pins := _board_pins(board)):
                        # Parity samples only the first 50 discrepancies. Look up every
                        # returned row against the physical index used by the probes.
                        pads = self.pads
                        nets = {
                            (p.refdes, p.pin): p.net
                            for name, p in pads.by_label.items()
                            if p.is_conductive
                            and pads.raw_counts[name] == 1
                            and p.refdes not in pads.duplicates
                        }
                        index = index.with_parity(
                            _compute_pcb_parity(
                                index.netlist.iter_pins(include_duplicates=True),
                                pins,
                                net_aliases=index.netlist.net_aliases,
                                pcb_aliases=board.net_aliases,
                            ),
                            pcb_nets=nets,
                        )
                self._pinouts[True] = index
            return self._pinouts[parity]

    @property
    def topology_scope(self):
        if self.pcb_index is None and len(self.documents) > 1:
            return {"topology_scope": "project_pages", "pcb_count": len(self.documents)}
        return self.scope

    @property
    def topology(self):
        return self.topology_for_radius(DEFAULT_DECAP_PROXIMITY_MM)

    def topology_for_radius(self, decap_proximity_mm: float):
        """Retain one graph per project. A changed radius reuses the parsed board and pins."""
        radius = validate_decap_proximity_mm(decap_proximity_mm)
        with self._lock:
            if self._topology is None or self._topology[0].decap_proximity_mm != radius:
                pins, board = self._topology_inputs
                graph = extract_board_topology(pins, board, decap_proximity_mm=radius)
                self._topology = graph, board
            return self._topology

    @_snapshot_property
    def _topology_inputs(self):
        from dataclasses import replace

        from eprjphys.adapters.topology import primary_pcb

        if len(self.documents) > 1:
            doc = (
                self.documents[self.pcb_index - 1]
                if self.pcb_index
                else primary_pcb(self.documents)
            )
            if doc.board_id:
                # Keep an unscoped query schematic-only. Matching SCH ownership
                # also prevents mixing revisions that repeat every designator.
                board = self.board if self.pcb_index else None
                pins = extract_project_pinout(
                    self.path,
                    board=board,
                    board_loader=lambda: None,
                    include_pcb_parity=False,
                    schematic_board=doc.board_id,
                )
                self.confirm_current()
                if not pins.components:
                    self.require_single()
                if board is None:
                    note = f"按器件数选择 {doc.title} 的原理图，指定 pcb_index 可切换板卡。"
                    pins = replace(pins, parse_warnings=(*pins.parse_warnings, note))
                return pins, board

        # The topology reader ignores parity. Reuse a previously indexed pin directory.
        index = self._pinouts.get(True) or self.pinout(False)
        if self.pcb_index is None and len(self.documents) > 1:
            # Multiple documents can reuse every designator and record ID. Without
            # an explicit selection, only the project pages can describe a graph.
            if not index.netlist.components:
                self.require_single()
            return index.netlist, None

        board = None
        if self.path.suffix.lower() not in {".json", ".esch2", ".esch"}:
            try:
                board = self.board
            except (ValueError, FileNotFoundError):
                if not index.netlist.components:
                    raise
        return index.netlist, board

    def _trim_ports(self):
        # Individual readings use the space left by whole measurement snapshots.
        budget = min(_MAX_PORT_BYTES, _MAX_SAVED_BYTES - self._saved_bytes)
        while self._dc_ports and (self._port_bytes > budget or len(self._dc_ports) > _MAX_DC_PORTS):
            key, value = self._dc_ports.popitem(last=False)
            self._port_bytes -= len(key) + len(value)
            _count("dc_port_evictions")

    def measure_dc_port(self, key: tuple, solve: Callable) -> dict:
        """Reuse a solved excitation on this board at one pitch. Never retain a mesh."""
        encoded = encode_json(key)
        with self._measure_lock:
            if encoded in self._dc_ports:
                _count("dc_port_hits")
                self._dc_ports.move_to_end(encoded)
                return json.loads(self._dc_ports[encoded])
            _count("dc_port_misses")
            result = solve()
            if result["status"] == "solved":
                # Store before the caller adds any comparison or sensitivity fields.
                raw = encode_json(result)
                size = len(encoded) + len(raw)
                if size <= min(_MAX_PORT_BYTES, _MAX_SAVED_BYTES - self._saved_bytes):
                    self._dc_ports[encoded] = raw
                    self._port_bytes += size
                    self._trim_ports()
            return result

    def measure(self, action: str, options: dict, solve: Callable) -> dict:
        """Return isolated numerical results. Key every port, transform and solve condition."""
        key = (action, json.dumps(options, sort_keys=True, allow_nan=False))
        # Independent of the reader lock so a long solve does not block directory paging.
        with self._measure_lock:
            if key in self._replies:
                _count("measurement_hits")
                self._replies.move_to_end(key)
                return self._replies[key].read()
            _count("measurement_misses")
            result = solve()
            raw = encode_json(result)
            saved = JsonSnapshot.fit(raw, min(_MAX_REPLY_BYTES, _MAX_SAVED_BYTES))
            if saved is not None:
                if saved.codec != "plain":
                    _count("measurement_compressed")
                self._replies[key] = saved
                self._saved_bytes += len(saved)
                while len(self._replies) > _MAX_REPLIES or self._saved_bytes > _MAX_SAVED_BYTES:
                    self._saved_bytes -= len(self._replies.popitem(last=False)[1])
                    _count("measurement_evictions")
                self._trim_ports()
            else:
                _count("measurement_oversize")
            # On the first call too, never expose mutable lists owned by a cached scene.
            return json.loads(raw)


@lru_cache(maxsize=6)
def _documents(path: Path, stamp: bytes):
    documents = pcb_documents(path)
    if stamp != _source_stamp(path):
        raise ValueError("Project changed during board discovery. Refresh with board_path.")
    return documents


@lru_cache(maxsize=3)
def _snapshot(path: Path, stamp: bytes, pcb_index: int | None) -> Project:
    return Project(path, stamp, pcb_index)


def _selector(path, stamp, pcb_index):
    if pcb_index is None:
        return None
    count = len(_documents(path, stamp))
    if type(pcb_index) is not int or not 1 <= pcb_index <= count:
        raise ValueError("Invalid pcb_index. Use board neighborhood with view=boards.")
    return pcb_index if count > 1 else None


def read_project(source: Path, pcb_index: int | None = None) -> Project:
    try:
        path = source.resolve(strict=True)
    except OSError as exc:
        if (
            exc.errno == errno.ENAMETOOLONG
            or getattr(exc, "winerror", None) in (123, 206)
            # CPython can reject the whole path before making a Windows API call.
            or (exc.errno is None and "path too long" in str(exc).lower())
        ):
            raise ValueError("Invalid or overlong board path. Supply a saved PCB path.") from exc
        raise
    if path.is_file() and path.suffix.lower() == ".eprj3":
        path = path.parent
    stamp = _source_stamp(path)
    return _snapshot(path, stamp, _selector(path, stamp, pcb_index))


def cache_info() -> dict:
    """Process-local reads only. Model prompt usage belongs to the calling client."""
    with _STATS_LOCK:
        return {
            "snapshots": _snapshot.cache_info()._asdict(),
            "directories": _documents.cache_info()._asdict(),
            **{
                k: _COUNTERS[k]
                for k in (
                    "measurement_hits",
                    "measurement_misses",
                    "measurement_evictions",
                    "measurement_compressed",
                    "measurement_oversize",
                    "dc_port_hits",
                    "dc_port_misses",
                    "dc_port_evictions",
                )
            },
        }


def clear_projects() -> None:
    _snapshot.cache_clear()
    _documents.cache_clear()
    with _FILE_STAMP_LOCK:
        _FILE_STAMPS.clear()
    with _STATS_LOCK:
        _COUNTERS.clear()
