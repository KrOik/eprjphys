"""Positive-real per-unit-length models. +jwt convention. See docs/si-models.md."""

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from eprjphys.core.touchstone import MIX as MIX
from eprjphys.core.units import CU_RHO_20C, NOMINAL_1OZ_COPPER_MM

C0 = 299792458.0
MU0 = 4e-7 * math.pi
RHO = CU_RHO_20C
ROUGHNESS = {"smooth": (0, 0), "hvlp": (0.35e-6, 0.6), "standard_ed": (1.5e-6, 1.5)}
ROUGHNESS_MODELS = ("huray", "groisse", "hammerstad")


def roughness_parameters(roughness="hvlp", roughness_model="huray", rq_um=None):
    """Resolve foil presets separately from RMS measurements (in micrometres)."""
    if roughness not in ROUGHNESS or roughness_model not in ROUGHNESS_MODELS:
        raise ValueError("Unknown copper foil or roughness model")
    if rq_um is not None:
        if roughness_model == "huray":
            raise ValueError("rq_um requires groisse or hammerstad, Huray uses radius and area")
        if isinstance(rq_um, bool) or not math.isfinite(rq_um) or rq_um < 0:
            raise ValueError("rq_um must be finite and nonnegative")
        return rq_um * 1e-6, None
    radius, area = ROUGHNESS[roughness]
    return radius, area if roughness_model == "huray" else None


@dataclass(frozen=True)
class LineSpec:
    length_mm: float
    z0_ohm: float = 50
    eps_eff: float = 3.2
    width_mm: float = 0.18
    t_mm: float = NOMINAL_1OZ_COPPER_MM
    er: float = 4.2
    tan_delta: float = 0.018
    roughness: str = "hvlp"
    h_mm: float = 0.12
    microstrip: bool = True
    roughness_model: str = "huray"
    rq_um: float | None = None
    temp_c: float = 20.0

    def __post_init__(self):
        roughness_parameters(self.roughness, self.roughness_model, self.rq_um)
        if (
            any(not 0 < x < math.inf for x in (self.width_mm, self.t_mm, self.h_mm, self.z0_ohm))
            or not 0 <= self.length_mm < math.inf
            or not (1 <= self.eps_eff < math.inf and 1 <= self.er < math.inf)
            or not 0 <= self.tan_delta <= 0.12
            or not math.isfinite(self.temp_c)
            or not (-55.0 <= self.temp_c <= 250.0)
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


@lru_cache(maxsize=1)
def _dispersion_nodes():
    x, w = np.polynomial.legendre.leggauss(32)
    return (x + 1) / 2, w / 2


def _rms_correction(x, model):
    """Excess surface impedance normalized to the smooth skin resistance.

    x = Rq / skin depth. The measured law specifies excess *resistance*
    k(x) only. For +jwt, the subtracted dispersion integral for reactance,
    after pairing frequencies f*t² and f/t², is
    4/pi integral_0^1 (k(x/t) - t²*k(x*t))/(1-t^4) dt.
    This avoids applying a noncausal real gain to the complex skin impedance.
    """

    def excess(ratio):
        if model == "groisse":
            return np.exp(-((0.5 / np.maximum(ratio, 1e-100)) ** 1.6))
        return 2 / np.pi * np.arctan(1.4 * ratio**2)

    u, w = _dispersion_nodes()
    # Cluster nodes near t ~ x at low frequencies, including the DC limit.
    r = np.asarray(x)[..., None]
    scale = np.clip(r, 1e-12, 1)
    den = 1 - u + scale * u
    t = scale * u / den
    integrand = (excess(r / t) - t**2 * excess(r * t)) / (1 - t**4)
    return excess(x) + (4j / np.pi) * np.sum(w * integrand * scale / den**2, axis=-1)


def series_shunt(f_hz, line):
    f = np.asarray(f_hz, float)
    if not np.isfinite(f).all() or np.any(f < 0):
        raise ValueError("Frequency must be finite and nonnegative")
    s = 2j * np.pi * f
    v = C0 / math.sqrt(line.eps_eff)
    if line.temp_c == 20.0:
        rho_t = RHO
    else:
        from eprjphys.solvers.multiphysics_core import copper_resistivity

        rho_t = copper_resistivity(line.temp_c)
    dc = rho_t * 1e6 / (line.width_mm * line.t_mm)
    # Surface current path includes a distributed return. Join DC and skin asymptotes.
    skin = np.sqrt(s * MU0 * rho_t) * 1e3 / (line.width_mm + line.t_mm)
    metal = np.sqrt(dc**2 + skin**2)
    radius, area = roughness_parameters(line.roughness, line.roughness_model, line.rq_um)
    if line.roughness_model == "huray":
        u = radius * np.sqrt(s * MU0 / rho_t)
        metal += skin * 1.5 * area * u / (1 + u)
    elif radius:
        ratio = radius * np.sqrt(np.pi * f * MU0 / rho_t)
        metal += skin.real * _rms_correction(ratio, line.roughness_model)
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


def _solve_ports(a, b):
    if a.shape[-1] == 2:
        u, v = a[..., 0, 0], a[..., 0, 1]
        w, z = a[..., 1, 0], a[..., 1, 1]
        det = u * z - v * w
        # Delegate singular and ill-conditioned cases to pivoted LAPACK.
        if np.all(abs(det) > 1e-9 * np.max(abs(a), axis=(-2, -1)) ** 2):
            return abcd(z, -v, -w, u) @ b / det[..., None, None]
    return np.linalg.solve(a, b)


def admittance(scattering_matrix, ref=50.0):
    eye = np.eye(scattering_matrix.shape[-1])
    return _solve_ports(eye + scattering_matrix, eye - scattering_matrix) / ref


def cascade(a, b):
    """Redheffer star product for equally sized input/output port groups."""
    n = a.shape[-1] // 2
    a11, a12, a21, a22 = a[..., :n, :n], a[..., :n, n:], a[..., n:, :n], a[..., n:, n:]
    b11, b12, b21, b22 = b[..., :n, :n], b[..., :n, n:], b[..., n:, :n], b[..., n:, n:]
    x = _solve_ports(np.eye(n) - a22 @ b11, a21)
    y = _solve_ports(np.eye(n) - b11 @ a22, b12)
    return np.concatenate(
        [
            np.concatenate([a11 + a12 @ b11 @ x, a12 @ y], axis=-1),
            np.concatenate([b21 @ x, b22 + b21 @ a22 @ y], axis=-1),
        ],
        axis=-2,
    )
