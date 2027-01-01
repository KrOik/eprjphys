"""Shared signature-filtered keyword-argument dispatch helper."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any


def call_supported(
    fn: Callable[..., Any],
    *args: Any,
    drop_none_for_varkw: bool = False,
    **kwargs: Any,
) -> Any:
    """Invoke ``fn`` forwarding only keyword arguments accepted by its signature.

    When ``fn`` accepts ``**kwargs``:
    - If ``drop_none_for_varkw`` is ``False`` (default), all ``kwargs`` are
      forwarded unchanged.
    - If ``drop_none_for_varkw`` is ``True``, ``None``-valued keyword arguments
      are omitted unless explicitly named in ``fn``'s signature.
    """
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_varkw:
        if drop_none_for_varkw:
            filtered = {k: v for k, v in kwargs.items() if v is not None or k in params}
            return fn(*args, **filtered)
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


__all__ = ["call_supported"]
