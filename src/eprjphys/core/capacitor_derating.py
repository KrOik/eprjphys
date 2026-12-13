"""Package-level MLCC estimates. A measured c_at_bias (farads) takes precedence."""

import math

from .ir import Component
from .passive_fields import assumed_rating, bias_factor, capacitor_fields


def capacitor_properties(comp: Component):
    cap = capacitor_fields(comp)
    return cap.dielectric, cap.rated, cap.package


def derate_capacitor(comp, nominal_f, voltage_v, c_at_bias=None):
    kind, rating, size = capacitor_properties(comp)
    bias = abs(voltage_v)
    rated = rating or assumed_rating(bias)
    fraction = bias_factor(kind, size, bias / rated)
    effective = float(c_at_bias) if c_at_bias is not None else nominal_f * fraction
    if nominal_f <= 0 or effective <= 0 or not math.isfinite(effective):
        raise ValueError("Capacitance must be finite and positive")
    return dict(
        nominal_f=nominal_f,
        effective_f=effective,
        rated_voltage_v=rated,
        package=size,
        dielectric=kind,
        rating_source="board" if rating else "assumption",
        source="datasheet" if c_at_bias is not None else "estimate",
        overvoltage=bias > rated,
    )


def resolve_capacitor_derating(
    comp: Component | None,
    nominal_f: float,
    voltage_v: float,
    *,
    temperature_c: float = 25.0,
    model_spec=None,
    c_at_bias: float | None = None,
):
    """Single-source MLCC derating resolution shared by AC PDN and target-impedance studies.

    Priority:
    1. Explicit ``models.capacitors`` entry (4D :class:`CapacitorModelSpec`).
    2. Explicit ``c_at_bias`` override (datasheet / measured value at bias).
    3. Board component attributes + package-size bias estimate.
    """
    if model_spec is not None:
        from .component_models import CapacitorModelSpec

        spec = (
            model_spec
            if isinstance(model_spec, CapacitorModelSpec)
            else CapacitorModelSpec(**model_spec)
        )
        out = spec.derate(voltage_v, temperature_c)
        out.setdefault("source", "model")
        out.setdefault("overvoltage", bool(out.get("outside_rating")))
        out.setdefault("dielectric", spec.dielectric)
        out.setdefault("rated_voltage_v", spec.rated_v)
        return out
    if comp is not None:
        out = derate_capacitor(comp, nominal_f, voltage_v, c_at_bias=c_at_bias)
        out.setdefault("voltage_v", voltage_v)
        out.setdefault("temperature_c", temperature_c)
        out.setdefault("outside_rating", bool(out.get("overvoltage")))
        return out
    effective = float(c_at_bias) if c_at_bias is not None else float(nominal_f)
    if nominal_f <= 0 or effective <= 0 or not math.isfinite(effective):
        raise ValueError("Capacitance must be finite and positive")
    return dict(
        nominal_f=nominal_f,
        effective_f=effective,
        voltage_v=voltage_v,
        temperature_c=temperature_c,
        source="datasheet" if c_at_bias is not None else "estimate",
        outside_rating=False,
        overvoltage=False,
    )
