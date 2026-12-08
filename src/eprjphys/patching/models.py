"""Additive layout patch definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class PatchKind(StrEnum):
    WIDEN_TRACE = "widen_trace"
    ADD_THERMAL_VIA = "add_thermal_via"
    ADD_CURRENT_VIA = "add_current_via"
    ADD_STITCHING_VIA = "add_stitching_via"


@dataclass(frozen=True, slots=True)
class AdditivePatch:
    patch_id: str
    kind: PatchKind
    net: str
    layer: str
    params: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""
    fallback_advice: str = (
        "Dense routing blocked automatic edit; consider thickening copper or adjusting stackup."
    )
