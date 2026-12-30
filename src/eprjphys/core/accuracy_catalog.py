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
    "field_2d_mqs_fem": (2, "2D MQS eddy-current triangular FEM, Dowell and proximity calibrated"),
    "via_dc": (None, "Barrel DC resistance and thermal screening"),
    "thermal": (None, "Steady-state 2.5D heat conduction"),
}


@dataclass(frozen=True, slots=True)
class FrequencyBenchmark:
    """One specified coupon, not a confidence interval for arbitrary boards."""

    sensitivity_pct: float
    max_error_pct: float
    observed_error_pct: float
    reference: str
    sweep: str
    perturbation: str
    metric: str = "complex relative L2 (%)"
    test: str = "tests/test_frequency_references.py"


# The legacy uncertainty field is the *input sensitivity* of the indicated
# observable. Numerical error is separately guarded against an analytic model.
_BAND = "10 MHz to 20 GHz, 161 logarithmic samples"
_FREQUENCY = {
    "linear_channel": FrequencyBenchmark(
        3.25,
        1e-8,
        1.41e-13,
        "60 mm stripline S11/S21; continuous Debye quadrature and wave sum",
        _BAND,
        "S21, tan(delta) +20%, fixed Dk and nominal impedance",
    ),
    "mixed_mode": FrequencyBenchmark(
        5.20,
        1e-8,
        1.87e-13,
        "Unequal 60/62 mm legs; analytic sum and difference, four mixed S terms",
        _BAND,
        "Scd21, negative leg +0.1 mm",
    ),
    "plane_cavity": FrequencyBenchmark(
        31.46,
        0.08,
        0.066891,
        "500 x 5 mm TM10 edge transfer; open parallel plates, 2.5 mm mesh",
        "120 to 180 MHz, 0.5 MHz steps",
        "Z21, Dk +1% near resonance, loss tangent 0.02",
    ),
    "via_ladder": FrequencyBenchmark(
        0.38,
        0.0004,
        0.00030761,
        "0.45 mm span S11/S21; cylindrical TEM and nodal solve, fixed pad C",
        _BAND,
        "S21, return radius 0.90 to 0.99 mm, no stub",
    ),
    "radial_plate": FrequencyBenchmark(
        12.61,
        0.008,
        0.0068834,
        "Radial Zin; Bessel solution with 2 mOhm termination",
        _BAND,
        "Zin, return radius 0.90 to 0.99 mm",
    ),
    "coupled_lines": FrequencyBenchmark(
        18.47,
        0.07,
        0.057784,
        "Weak homogeneous stripline NEXT; first modal reflection",
        "40 mm, 50 ps edge",
        "NEXT, gap 0.30 to 0.33 mm",
        "relative peak error (%)",
    ),
    "pdn": FrequencyBenchmark(
        4.58,
        1e-8,
        1.19e-14,
        "One 0402 branch and series RL source; lumped parallel impedance",
        "1 kHz to 300 MHz, 181 logarithmic samples",
        "Z11, C at bias -10%",
    ),
    "mounting_esl": FrequencyBenchmark(
        3.43,
        0.01,
        0.0082017,
        "Two 1.6 mm barrels; closed regularized Neumann integral",
        "quasi-static, 0.3 mm drill",
        "Loop L, pitch 1.0 to 1.1 mm",
        "relative error (%)",
    ),
}


def tags(level, kind="board", document="Board geometry", note=""):
    if level in _FREQUENCY:
        bench = _FREQUENCY[level]
        accuracy = asdict(
            ModelAccuracyTag(
                level, bench.sensitivity_pct, bench.reference + "; fixture sensitivity only"
            )
        )
        accuracy["uncertainty_kind"] = "fixture_input_sensitivity"
        accuracy["benchmark"] = asdict(bench)
    else:
        accuracy = asdict(ModelAccuracyTag(level, *_MODELS[level]))
    return {
        "accuracy": accuracy,
        "source": asdict(ValueSource(kind, document, note)),
    }
