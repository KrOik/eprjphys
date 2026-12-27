"""Cache derived values by live board identity and invalidate them on edits."""

import threading
import weakref
from copy import deepcopy
from dataclasses import fields

# BoardGeometry is mutable, unhashable and value-comparable. Use identity
# weak references so equal but independently edited boards never share state.
_memo_lock = threading.RLock()
_board_memos = {}


def _board_stamp(board):
    # Primitive dataclasses are frozen. Snapshot only containers and mutable maps.
    state = []
    for field in fields(board):
        value = getattr(board, field.name)
        if field.name == "stackup_detection":
            value = deepcopy(value)
        elif isinstance(value, list):
            value = tuple(value)
        elif isinstance(value, dict):
            value = tuple(value.items())
        state.append(value)
    state.extend((c.attributes.copy(), c.pin_functions.copy(), c.pin_types.copy())
                 for c in board.components)
    state.extend(deepcopy(v.fields) for v in board.variants)
    return state


def memoized_board_value(board, compute):
    from eprjphys.core.ota_registry import get_active_ota_snapshot
    key = id(board)
    ota = get_active_ota_snapshot()
    stamp = _board_stamp(board)

    def discard(ref):
        with _memo_lock:
            if _board_memos.get(key, (None,))[0] is ref:
                _board_memos.pop(key)

    with _memo_lock:
        entry = _board_memos.get(key)
        if entry is None or entry[0]() is not board or entry[1] is not ota or entry[2] != stamp:
            entry = (weakref.ref(board, discard), ota, stamp, {})
            _board_memos[key] = entry
        cache = entry[3]
        if compute in cache:
            return cache[compute]
    value = compute(board)
    with _memo_lock:
        return cache.setdefault(compute, value)
