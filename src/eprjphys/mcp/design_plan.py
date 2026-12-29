"""Backward-compatible re-export shim for `eprjphys.orchestration.design_plan`."""

import sys as _sys

import eprjphys.orchestration.design_plan as _impl

_sys.modules[__name__] = _impl
