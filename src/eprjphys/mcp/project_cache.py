"""Backward-compatible re-export shim for ``eprjphys.orchestration.project_cache``."""

from __future__ import annotations

import sys

from eprjphys.orchestration import project_cache as _impl

sys.modules[__name__] = _impl
