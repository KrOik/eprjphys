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
    # Log-average radius for the shorting boundary of the via fence; when no
    # return vias bridge the cavity, extend to an unbridged board-scale cavity radius.
    radius = (
        math.exp(sum(math.log(max(r0 * 1.01, r)) for r in spec.returns_mm) / len(spec.returns_mm))
        if spec.returns_mm
        else max(15.0, r0 * 20.0)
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
    f = np.asarray(f_hz, float)
    s = 2j * np.pi * f
    if spec.returns_mm:
        z = np.full(f.shape, 0.002 / len(spec.returns_mm), dtype=complex)
        loss_factor = np.ones(f.shape, dtype=complex)
    else:
        # Unbridged parallel-plate cavity: open outer boundary (high-Z capacitive return
        # with causal substrate loss + radiation/edge damping, no false 2 mOhm DC short).
        r_ext = max(15.0, (spec.antipad_mm / 2) * 20.0) * 0.001
        z_wave = math.sqrt(MU0 / (EPS0 * spec.er)) * (height_mm * 0.001) / (2 * math.pi * r_ext)
        z = np.full(f.shape, max(1e6, z_wave), dtype=complex)
        z = np.where(f > 0, 1.0 / (1.0 / z_wave * np.minimum(1.0, (f / 2e9) ** 2) + 1e-9), 1e9)
        loss_factor = djordjevic_sarkar(f, 1.0, max(spec.stub_tan_delta, 0.015))
    for inductance, c in reversed(radial_cells(spec, height_mm)):
        yc = s * c * loss_factor
        z = s * inductance + z / (1 + yc * z)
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
