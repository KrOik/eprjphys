"""Machine-readable physical provenance and conservation audit contracts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

ModelBasis = Literal["analytical", "empirical", "numerical", "measured"]
ConfidenceLevel = Literal["verified", "screen_only", "unverified"]
MaterialBasis = Literal["design_verified", "nominal_assumed", "user_override"]

_VALID_MODEL_BASES: frozenset[str] = frozenset({"analytical", "empirical", "numerical", "measured"})
_VALID_CONFIDENCE_LEVELS: frozenset[str] = frozenset({"verified", "screen_only", "unverified"})


def _validate_nonneg_optional(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number or None, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value}")
    return val


@dataclass(frozen=True, slots=True)
class ConservationAudit:
    """Conservation and PDE residual audit record for a solver run."""

    checked: bool
    passed: bool
    kcl_rel_error: float | None = None
    energy_rel_error: float | None = None
    max_interior_residual: float | None = None
    tolerance: float = 1e-6
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.tolerance, bool)
            or not isinstance(self.tolerance, (int, float))
            or not math.isfinite(float(self.tolerance))
            or float(self.tolerance) <= 0.0
        ):
            raise ValueError(f"tolerance must be finite and > 0, got {self.tolerance}")
        _validate_nonneg_optional(self.kcl_rel_error, "kcl_rel_error")
        _validate_nonneg_optional(self.energy_rel_error, "energy_rel_error")
        _validate_nonneg_optional(self.max_interior_residual, "max_interior_residual")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "checked": bool(self.checked),
            "passed": bool(self.passed),
            "kcl_rel_error": (
                None if self.kcl_rel_error is None else float(self.kcl_rel_error)
            ),
            "energy_rel_error": (
                None if self.energy_rel_error is None else float(self.energy_rel_error)
            ),
            "max_interior_residual": (
                None
                if self.max_interior_residual is None
                else float(self.max_interior_residual)
            ),
            "tolerance": float(self.tolerance),
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class PhysicsProvenance:
    """Structured physical model classification, bounds, and verification metadata."""

    model_basis: ModelBasis
    governing_equation: str
    material_basis: str
    validity_bounds: tuple[str, ...]
    failure_conditions: tuple[str, ...]
    confidence_level: ConfidenceLevel
    conservation: ConservationAudit | None = None

    def __post_init__(self) -> None:
        if self.model_basis not in _VALID_MODEL_BASES:
            raise ValueError(
                f"model_basis must be one of {sorted(_VALID_MODEL_BASES)}, "
                f"got {self.model_basis!r}"
            )
        if not self.governing_equation or not self.governing_equation.strip():
            raise ValueError("governing_equation must be non-empty")
        if not self.material_basis or not self.material_basis.strip():
            raise ValueError("material_basis must be non-empty")
        if self.confidence_level not in _VALID_CONFIDENCE_LEVELS:
            raise ValueError(
                f"confidence_level must be one of {sorted(_VALID_CONFIDENCE_LEVELS)}, "
                f"got {self.confidence_level!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "model_basis": self.model_basis,
            "governing_equation": self.governing_equation,
            "material_basis": self.material_basis,
            "validity_bounds": list(self.validity_bounds),
            "failure_conditions": list(self.failure_conditions),
            "confidence_level": self.confidence_level,
            "conservation": None if self.conservation is None else self.conservation.to_dict(),
        }
