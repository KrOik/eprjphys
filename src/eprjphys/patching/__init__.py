"""Free-space additive layout patches and DRC-gated rollback."""

from __future__ import annotations

from eprjphys.patching.gate import GateOutcome, PatchGate
from eprjphys.patching.models import AdditivePatch, PatchKind

__all__ = ["AdditivePatch", "GateOutcome", "PatchGate", "PatchKind"]
