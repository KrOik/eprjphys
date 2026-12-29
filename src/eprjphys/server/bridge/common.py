"""Backward-compatible re-export shim for `eprjphys.orchestration.bridge_common`."""

import sys as _sys

import eprjphys.orchestration.bridge_common as _impl

_sys.modules[__name__] = _impl
