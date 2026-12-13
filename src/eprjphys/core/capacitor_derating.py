"""Package-level MLCC estimates. A measured c_at_bias (farads) takes precedence."""

import math
import re

from .ir import Component


def capacitor_properties(comp: Component):
    attrs = comp.attributes
    text = " ".join([comp.value, comp.part_class, *map(str, attrs.values())])
    voltage = re.search(r"(?i)(\d+(?:\.\d+)?)\s*V(?:DC)?\b", text)
    rating = float(voltage[1]) if voltage else None
    if rating is None:
        for key, v in attrs.items():
            if key.lower().replace(" ", "_") in (
                "rated_voltage",
                "rated_voltage_v",
                "voltage",
                "耐压",
            ) and re.fullmatch(r"\d+(\.\d+)?", str(v)):
                rating = float(v)
    material = re.search("C0G|NP0|X[57]R|Y5V|polymer|tantal|聚合物|钽", text, re.I)
    package = re.search(
        "0201|0402|0603|0805|1206|1210",
        " ".join([comp.footprint_name, comp.footprint, attrs.get("package", "")]),
    )
    return (
        material[0].upper() if material else "unknown",
        rating or None,
        package[0] if package else "unknown",
    )


def derate_capacitor(comp, nominal_f, voltage_v, c_at_bias=None):
    kind, rating, size = capacitor_properties(comp)
    bias = abs(voltage_v)
    rated = rating or next(
        (x for x in (2.5, 4, 6.3, 10, 16, 25, 50, 100) if x >= bias * 1.8), bias * 1.8
    )
    depth = {
        "0201": 0.88,
        "0402": 0.80,
        "0603": 0.70,
        "0805": 0.58,
        "1206": 0.48,
        "1210": 0.40,
    }.get(size, 0.7)
    scale = {"X5R": 1.05, "X7R": 0.9, "Y5V": 1.3}.get(kind, 0.0)
    fraction = 1 - min(0.95, depth * scale * min(bias / rated, 1) ** 1.25)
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
