"""Provenance and indicative engineering uncertainty, not statistical guarantees."""

from dataclasses import asdict, dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class ValueSource:
    kind: Literal["board", "datasheet", "standard", "preset", "estimate", "assumption"]
    document: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True)
class ModelAccuracyTag:
    level: str
    typical_uncertainty_pct: float | None
    reference_basis: str


_MODELS = {
    "formula_microstrip": (8, "Hammerstad-Jensen / Wheeler, nominal geometry"),
    "field_2d_fvm": (3, "Quasi-static finite volume, nominal cross-section"),
    "field_2d_fem": (2, "Quadratic triangular elements, nominal cross-section"),
    "via_dc": (None, "Barrel DC resistance and thermal screening"),
    "via_ladder": (None, "Radial parallel plates, annular fringe and open stub"),
    "linear_channel": (None, "Dispersive RLGC, linear terminations, PRBS7"),
    "coupled_lines": (None, "Weak coupling, first-order step response"),
    "pdn": (None, "Series RLC and plane spreading model"),
    "thermal": (None, "Steady-state 2.5D heat conduction"),
}


def tags(level, kind="board", document="Board geometry", note=""):
    return {
        "accuracy": asdict(ModelAccuracyTag(level, *_MODELS[level])),
        "source": asdict(ValueSource(kind, document, note)),
    }
