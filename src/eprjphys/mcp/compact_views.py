"""Backward-compatible re-export shim for ``eprjphys.orchestration.compact_views``."""

from __future__ import annotations

import sys

from eprjphys.orchestration import compact_views as _impl

sys.modules[__name__] = _impl
