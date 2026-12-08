"""Free-space additive layout patches and DRC-gated rollback."""

from __future__ import annotations

from eprjphys.patching.gate import GateOutcome, PatchGate
from eprjphys.patching.generator import (
    DowngradedRecommendation,
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    PatchGenerationResult,
    ThermalHotspot,
    generate_additive_patches,
    snap_mm_to_mil_grid,
    snap_point_to_mil_grid,
    verify_patch_clearance,
)
from eprjphys.patching.models import AdditivePatch, PatchKind

__all__ = [
    "AdditivePatch",
    "DowngradedRecommendation",
    "GateOutcome",
    "IrDropHotspot",
    "OverloadedViaSpec",
    "PatchConstraints",
    "PatchGate",
    "PatchGenerationResult",
    "PatchKind",
    "ThermalHotspot",
    "generate_additive_patches",
    "snap_mm_to_mil_grid",
    "snap_point_to_mil_grid",
    "verify_patch_clearance",
]
