"""Abstract EDA adapter protocol for loading geometry and gating layout patches."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from eprjphys.core.ir import BoardGeometry

if TYPE_CHECKING:
    from eprjphys.patching.models import AdditivePatch


@dataclass(frozen=True, slots=True)
class DrcIssue:
    rule: str
    severity: str
    message: str
    x_mm: float | None = None
    y_mm: float | None = None
    layer: str | None = None


@dataclass(slots=True)
class DrcReport:
    passed: bool
    issues: list[DrcIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.issues if item.severity.lower() == "error")


class BoardAdapter(Protocol):
    """Contract shared by JLC EDA (.eprj3) and future KiCad adapters."""

    def load_board(self, project_path: Path) -> BoardGeometry: ...

    def apply_patch(self, patch: AdditivePatch) -> None: ...

    def rollback_patch(self, patch: AdditivePatch) -> None: ...

    def run_drc(self) -> DrcReport: ...
