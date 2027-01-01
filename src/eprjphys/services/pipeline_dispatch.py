"""Shared signature-filtered dispatch helper for delegating service calls to `eprjphys.pipeline`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from eprjphys.core.dispatch import call_supported as _call_supported


def call_supported(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` forwarding only keyword arguments accepted by its signature."""
    return _call_supported(fn, *args, drop_none_for_varkw=True, **kwargs)


__all__ = ["call_supported"]
