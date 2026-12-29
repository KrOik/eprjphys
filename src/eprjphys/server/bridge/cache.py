"""Backward-compatible re-export shim for `eprjphys.orchestration.bridge_cache`."""

import sys as _sys

import eprjphys.orchestration.bridge_cache as _impl

_sys.modules[__name__] = _impl
