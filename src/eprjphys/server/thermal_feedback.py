"""Backward-compatible re-export shim for `eprjphys.orchestration.thermal_feedback`."""

import sys as _sys

import eprjphys.orchestration.thermal_feedback as _impl

_sys.modules[__name__] = _impl
