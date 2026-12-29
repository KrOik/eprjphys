"""Shared signature-filtered dispatch helper for delegating service calls to `eprjphys.pipeline`."""

import inspect
from collections.abc import Callable
from typing import Any


def call_supported(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` forwarding only keyword arguments accepted by its signature."""
    sig = inspect.signature(fn)
    accepts_varkw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_varkw:
        filtered = {k: v for k, v in kwargs.items() if v is not None or k in sig.parameters}
        return fn(*args, **filtered)
    allowed = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(*args, **filtered)


__all__ = ["call_supported"]
