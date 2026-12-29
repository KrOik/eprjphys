"""Backward-compatible re-export shim for `eprjphys.orchestration.solver_disk_cache`."""

import sys as _sys

import eprjphys.orchestration.solver_disk_cache as _impl

_sys.modules[__name__] = _impl
