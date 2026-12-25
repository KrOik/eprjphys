"""Bounded, vault-scoped snapshots for interactive study and inspection details."""

import json
import secrets
import threading
import zlib
from collections import OrderedDict

import numpy as np

from eprjphys.core.json_snapshot import encode_json
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def _pack_page(kind, page):
    """Keep full-precision spectrum columns out of the decimal JSON payload."""
    spectrum = page.get("spectrum") if kind == "channel" and isinstance(page, dict) else None
    if not isinstance(spectrum, dict) or not spectrum:
        return zlib.compress(encode_json(page), 1)
    shapes, columns = {}, []
    for name, values in spectrum.items():
        column = np.asarray(values)
        if column.dtype != np.float64 or column.ndim not in (1, 2):
            return zlib.compress(encode_json(page), 1)
        if not np.isfinite(column).all():
            raise ValueError("Non-finite channel spectrum")
        shapes[name] = column.shape
        columns.append(column.tobytes())
    # A literal newline cannot occur inside compact JSON. Only this private
    # in-memory format uses a binary tail, in the order of the header keys.
    header = encode_json({**page, "spectrum": shapes})
    return zlib.compress(b"".join([header, b"\n", *columns]), 1)


def _unpack_page(raw):
    header, binary, tail = zlib.decompress(raw).partition(b"\n")
    page = json.loads(header)
    if binary:
        offset = 0
        for name, shape in page["spectrum"].items():
            count = shape[0] * (shape[1] if len(shape) == 2 else 1)
            values = np.frombuffer(tail, dtype=np.float64, count=count, offset=offset)
            page["spectrum"][name] = values.reshape(shape).tolist()
            offset += values.nbytes
    return page


class ResultPages:
    """Cache finalized, indexed JSON pages. Reading a page never starts a solver."""

    def __init__(self, *, capacity=16, max_bytes=64 * 1024 * 1024):
        self.capacity = capacity
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._pages = OrderedDict()
        self._used = 0

    def save(self, vault, token, kind, pages, *, session=None):
        parts = []
        size = 0
        for page in pages:
            check_solver_cancelled()
            part = _pack_page(kind, page)
            parts.append(part)
            size += len(part)
            if size > self.max_bytes:
                return None
        key = secrets.token_hex(16)
        check_solver_cancelled()
        with self._lock:
            while self._pages and (
                len(self._pages) >= self.capacity or self._used + size > self.max_bytes
            ):
                _, (_, old_size) = self._pages.popitem(last=False)
                self._used -= old_size
            self._pages[vault, token, session, kind, key] = (parts, size)
            self._used += size
        return key

    def read(self, vault, token, kind, page_id, index, *, session=None):
        key = vault, token, session, kind, page_id
        with self._lock:
            parts, _ = self._pages[key]
            if type(index) is not int or not 0 <= index < len(parts):
                raise IndexError(index)
            self._pages.move_to_end(key)
            raw = parts[index]
        return _unpack_page(raw)

    def clear(self, vault, token=None):
        with self._lock:
            for key in list(self._pages):
                if key[0] == vault and (not token or token == key[1]):
                    self._used -= self._pages.pop(key)[1]

    def channel(self, vault, token, result, *, session=None):
        lanes = result.get("lanes", ())
        if len(lanes) <= 1:
            return result
        key = self.save(vault, token, "channel", lanes, session=session)
        if not key:
            return result
        rows = []
        for lane in lanes:
            row = dict(
                nets=lane["nets"],
                verdict=lane["verdict"],
                insertion_loss_db=lane["insertion_loss_db"],
                skew_ps=lane["skew_ps"],
                eye_height_mv=lane["eye"]["height_mv"],
            )
            if "profile" in lane:
                row["profile"] = lane["profile"]
            if "profile_source" in lane:
                row["profile_source"] = lane["profile_source"]
            rows.append(row)
        # Keep the complete study in the independent solver cache. Do not
        # mutate it when assembling a response for an interactive client.
        return {**result, "lanes": rows, "lane_page_id": key}
