"""Positive-real per-unit-length models. +jwt convention. See docs/si-models.md."""

import math
from dataclasses import dataclass

import numpy as np

from eprjphys.core.touchstone import MIX as MIX

C0 = 299792458.0
MU0 = 4e-7 * math.pi
RHO = 1.724e-8
ROUGHNESS = {"smooth": (0, 0), "hvlp": (0.35e-6, 0.6), "standard_ed": (1.5e-6, 1.5)}


@dataclass(frozen=True)
class LineSpec:
    length_mm: float
    z0_ohm: float = 50
    eps_eff: float = 3.2
    width_mm: float = 0.18
    t_mm: float = 0.035
    er: float = 4.2
    tan_delta: float = 0.018
    roughness: str = "hvlp"
    h_mm: float = 0.12
    microstrip: bool = True

    def __post_init__(self):
        if (
            min(self.width_mm, self.t_mm, self.h_mm, self.z0_ohm) <= 0
            or self.length_mm < 0
            or not (
                self.eps_eff >= 1
                and self.er >= 1
                and 0 <= self.tan_delta <= 0.12
                and self.roughness in ROUGHNESS
            )
        ):
            raise ValueError("Invalid RLGC parameters")

    @property
    def delay_s(self):
        return self.length_mm * 1e-3 * math.sqrt(self.eps_eff) / C0


def djordjevic_sarkar(f_hz, er, tan_delta, low=1e4, high=1e13):
    def log_term(f):
        return np.log((high + 1j * f) / (low + 1j * f))

    at_ref = log_term(1e9)
    scale = -er * tan_delta / at_ref.imag
    return er + scale * (log_term(np.asarray(f_hz)) - at_ref.real)


def series_shunt(f_hz, line):
    f = np.asarray(f_hz, float)
    if np.any(f < 0):
        raise ValueError("Frequency must be nonnegative")
    s = 2j * np.pi * f
    v = C0 / math.sqrt(line.eps_eff)
    dc = RHO * 1e6 / (line.width_mm * line.t_mm)
    # Surface current path includes a distributed return. Join DC and skin asymptotes.
    skin = np.sqrt(s * MU0 * RHO) * 1e3 / (line.width_mm + line.t_mm)
    metal = np.sqrt(dc**2 + skin**2)
    radius, area = ROUGHNESS[line.roughness]
    u = radius * np.sqrt(s * MU0 / RHO)
    metal += skin * 1.5 * area * u / (1 + u)
    z = metal + s * line.z0_ohm / v
    bulk = djordjevic_sarkar(f, line.er, line.tan_delta)
    fill = min(1, (line.eps_eff - 1) / max(line.er - 1, 1e-9))
    dielectric = line.eps_eff + fill * (bulk - line.er)
    if line.microstrip:
        # Low-frequency quadratic rise, with a damped Lorentz pole outside the design band.
        pole = 2 * np.pi * max(80e9, line.z0_ohm / (2 * MU0 * line.h_mm * 1e-3))
        strength = min(0.15 * line.eps_eff, max(0, line.er - line.eps_eff))
        dielectric += strength * (1 / (1 + 0.02 * s / pole + (s / pole) ** 2) - 1)
    y = s * dielectric / (v * line.z0_ohm * line.eps_eff)
    return z, y


def rlgc(f_hz, line):
    omega = 2 * np.pi * np.asarray(f_hz)
    z, y = series_shunt(f_hz, line)
    zl, yc = series_shunt(np.maximum(1, np.asarray(f_hz)), line)
    return (
        z.real,
        zl.imag / np.maximum(2 * np.pi, omega),
        y.real,
        yc.imag / np.maximum(2 * np.pi, omega),
    )


def abcd(a, b, c, d):
    return (
        np.stack(np.broadcast_arrays(a, b, c, d), axis=-1)
        .reshape(np.broadcast(a, b, c, d).shape + (2, 2))
        .astype(complex)
    )


def series(z):
    return abcd(1, z, 0, 1)


def shunt(y):
    return abcd(1, 0, y, 1)


def distributed(z, y, length_m):
    theta = np.sqrt(z * y) * length_m
    factor = length_m * np.sinc(theta / (1j * np.pi))
    a = np.cosh(theta)
    return abcd(a, z * factor, y * factor, a)


def line_abcd(f_hz, line):
    return distributed(*series_shunt(f_hz, line), line.length_mm * 0.001)


def scattering(m, ref=50.0):
    a, b, c, d = m[..., 0, 0], m[..., 0, 1] / ref, m[..., 1, 0] * ref, m[..., 1, 1]
    den = a + b + c + d
    # Reciprocal primitives, avoid subtractive cancellation in AD-BC at a notch.
    return abcd((a + b - c - d) / den, 2 / den, 2 / den, (d + b - c - a) / den)


# physical port order P-in, N-in, P-out, N-out. Mixed order d-in,c-in,d-out,c-out.
def modal_network(odd, even, basis=MIX[:2, :2]):
    modal = np.zeros(odd.shape[:-2] + (4, 4), complex)
    modal[..., ::2, ::2] = odd
    modal[..., 1::2, 1::2] = even
    transform = np.kron(np.eye(2), basis) if basis is not None else np.eye(4)
    return transform.T @ modal @ transform


def admittance(scattering_matrix, ref=50.0):
    eye = np.eye(scattering_matrix.shape[-1])
    return np.linalg.solve(eye + scattering_matrix, eye - scattering_matrix) / ref


def cascade(a, b):
    """Redheffer star product for equally sized input/output port groups."""
    n = a.shape[-1] // 2
    a11, a12, a21, a22 = a[..., :n, :n], a[..., :n, n:], a[..., n:, :n], a[..., n:, n:]
    b11, b12, b21, b22 = b[..., :n, :n], b[..., :n, n:], b[..., n:, :n], b[..., n:, n:]
    x = np.linalg.solve(np.eye(n) - a22 @ b11, a21)
    y = np.linalg.solve(np.eye(n) - b11 @ a22, b12)
    return np.concatenate(
        [
            np.concatenate([a11 + a12 @ b11 @ x, a12 @ y], axis=-1),
            np.concatenate([b21 @ x, b22 + b21 @ a22 @ y], axis=-1),
        ],
        axis=-2,
    )
