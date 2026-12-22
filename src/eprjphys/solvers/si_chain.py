"""Reciprocal line, radial plate and lumped networks shared by vias and channels."""

import math
from dataclasses import replace

import numpy as np

from .si_line_rlgc import (
    C0,
    MU0,
    distributed,
    djordjevic_sarkar,
    line_abcd,
    series,
    series_shunt,
    shunt,
)

EPS0 = 1 / (MU0 * C0**2)


def radial_cells(spec, height_mm):
    """LC discretization of radial TEM equations L'=mu*h/(2pi*r), C'=eps*2pi*r/h."""
    r0 = spec.antipad_mm / 2
    # Log-average radius for the shorting boundary of the via fence.
    radius = (
        math.exp(sum(math.log(max(r0 * 1.01, r)) for r in spec.returns_mm) / len(spec.returns_mm))
        if spec.returns_mm
        else 3.0
    )
    h = height_mm * 0.001
    # Place each annular shunt at its capacitance-weighted centroid in
    # log r, where series L is uniform. End-stamping biases the whole sweep.
    rings = np.geomspace(r0, max(radius, r0 * 1.01), 13) * 0.001
    slope = MU0 * h / (2 * math.pi)
    cells = []
    tail = 0.0
    for a, b in zip(rings, rings[1:], strict=False):
        width = math.log(b / a)
        center = width / (-math.expm1(-2 * width)) - 0.5
        cells.append((tail + slope * center, EPS0 * spec.er * math.pi * (b * b - a * a) / h))
        tail = slope * (width - center)
    return [*cells, (tail, 0.0)]


def plate_impedance(f_hz, spec, height_mm):
    s = 2j * np.pi * np.asarray(f_hz)
    z = 0.002 / max(1, len(spec.returns_mm))
    for inductance, c in reversed(radial_cells(spec, height_mm)):
        z = s * inductance + z / (1 + s * c * z)
    return z


def chain_abcd(f, elements, sections=None):
    """Tree Schur reduction. Each tap stamps its driving-point admittance at its junction."""
    s = 2j * np.pi * f

    def line_matrix(line):
        # Same frequency samples and cross-section, independent of length.
        # Preserve every segment and the order of matrix multiplication.
        if sections is None:
            return line_abcd(f, line)
        key = replace(line, length_mm=0)
        if key not in sections:
            if len(sections) >= 64:
                sections.clear()
            sections[key] = series_shunt(f, line)
        return distributed(*sections[key], line.length_mm * 0.001)

    result = np.broadcast_to(np.eye(2), (len(f), 2, 2))
    for kind, p in elements:
        if kind == "line":
            m = line_matrix(p)
        elif kind in ("tap", "stub"):
            branch = chain_abcd(f, p, sections) if kind == "tap" else line_matrix(p)
            m = shunt(branch[:, 1, 0] / branch[:, 0, 0])
        elif kind == "cap":
            m = shunt(s * p)
        elif kind == "fringe":
            cap, loss = p
            m = shunt(s * cap * djordjevic_sarkar(f, 1.0, loss))
        elif kind == "plate":
            m = series(plate_impedance(f, *p))
        elif kind == "res":
            m = series(p)
        elif kind == "ind":
            m = series(s * p)
        elif kind == "block":
            m = series(1 / (s * p + 1e-25))
        else:
            raise ValueError(f"Unsupported primitive {kind}")
        result = result @ m
    return result
