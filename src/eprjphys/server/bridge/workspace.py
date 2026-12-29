"""Backward-compatible re-export shim for `eprjphys.orchestration.bridge_workspace`."""

import sys as _sys

import eprjphys.orchestration.bridge_workspace as _impl

_sys.modules[__name__] = _impl
