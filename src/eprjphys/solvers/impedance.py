"""Quasi-static SI impedance & differential-pair skew pre-check (zero LLM dependency).

Deterministic transmission-line screening grounded in closed-form physics:

- Microstrip: Hammerstad-Jensen (1980) effective permittivity and characteristic
  impedance with the IPC-2141 / Wheeler finite-thickness width correction
  ``w_eff = w + (t / pi) * (1 + ln(2 h / t))``.
- Stripline: Wheeler / Wadell finite-thickness symmetric stripline; asymmetric
  (offset) stripline via the Cohn / Wadell parallel combination of the two
  symmetric half-geometries ``Z = 2 Z(b1) Z(b2) / (Z(b1) + Z(b2))``.
- Edge-coupled pairs: IPC-2141 coupling factors
  (microstrip ``k = 0.48 exp(-0.96 s/h)``, stripline ``k = 0.347 exp(-2.9 s/b)``)
  with ``Z_odd = Z0 (1 - k)``, ``Z_even = Z0^2 / Z_odd`` and ``Z_diff = 2 Z_odd``.

The board scanner walks :class:`~eprjphys.core.ir.BoardGeometry` traces, infers the
per-layer stackup geometry, checks single-ended impedance / mid-net impedance steps,
detects complementary differential pairs and measures coupling gap, coupled ratio,
length skew and delay skew.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon

from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    is_gpio_pin_segment,
    is_ground_like_net,
    is_non_high_speed_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
    split_compound_net_segments,
    summarize_unassigned_copper,
)
from eprjphys.core.ota_registry import get_ota_compiled
from eprjphys.core.payload import (
    PREC_MM,
    PREC_RATIO,
    compact_value,
    quantize_float,
    truncate_top_n,
)
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.units import MIL_TO_MM as MIL_TO_MM
from eprjphys.core.units import NOMINAL_1OZ_COPPER_MM
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, study_progress

SPEED_OF_LIGHT_M_S: float = 299_792_458.0
VACUUM_PERMITTIVITY_F_M: float = 8.854_187_812_8e-12

DEFAULT_COPPER_THICKNESS_MM: float = NOMINAL_1OZ_COPPER_MM
DEFAULT_BOARD_THICKNESS_MM: float = 1.6
DEFAULT_OUTER_PREPREG_MM: float = 0.2
DEFAULT_SOLDERMASK_ER: float = 3.8
DEFAULT_SOLDERMASK_C1_MM: float = 0.03048  # 1.2 mil over substrate
DEFAULT_SOLDERMASK_C2_MM: float = 0.01524  # 0.6 mil over copper trace
DEFAULT_SOLDERMASK_C3_MM: float = 0.03048  # 1.2 mil between traces
DEFAULT_ETCH_FACTOR: float = 4.0  # JLC typical ~0.7 mil undercut for 1 oz Cu
_SOLDERMASK_FILL_ALPHA: float = 2.8
_SOLDERMASK_GAP_BOOST: float = 0.25
_CPWG_DETECTION_RATIO: float = 3.0
_MIN_DIELECTRIC_MM: float = 0.05
_MIN_WIDTH_MM: float = 1.0e-4
_SYMMETRY_REL_TOL: float = 0.05
_ENDPOINT_DECIMALS: int = 3
_SAMPLE_STEP_MM: float = 0.5
_PREC_OHM: int = 3
_PREC_PS: int = 3

# Differential-pair naming families, evaluated in priority order.
# Groups: ``pre`` (pair base), ``pol`` (polarity token), ``suf`` (lane or port suffix).
_DIFF_FAMILIES: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    # D+/D-, USB_D+/USB_D-, D+1/D-1, LVDS_CLK+/LVDS_CLK-
    (
        "pm_sign",
        re.compile(r"^(?P<pre>.+?)(?P<pol>[+-])(?P<suf>(?:[_\-.]?\d+)?(?:_\w+)?)$"),
        "+",
        "-",
    ),
    # D_PLUS/D_MINUS, DATA_PLUS/DATA_MINUS
    (
        "plus_minus",
        re.compile(
            r"^(?P<pre>.+?[_\-.]?)(?P<pol>PLUS|MINUS)(?P<suf>(?:[_\-.]?\d+)?)$",
            re.I,
        ),
        "PLUS",
        "MINUS",
    ),
    # D_POS/D_NEG, USB_POS/USB_NEG
    (
        "pos_neg",
        re.compile(
            r"^(?P<pre>.+?[_\-.]?)(?P<pol>POS|NEG)(?P<suf>(?:[_\-.]?\d+)?)$",
            re.I,
        ),
        "POS",
        "NEG",
    ),
    # USB_DP/USB_DM, DP/DM, UDP/UDM, HSDP/HSDM, USB_DP1/USB_DM1
    ("dp_dm", re.compile(r"^(?P<pre>.*D)(?P<pol>[PM])(?P<suf>\d*)$", re.I), "P", "M"),
    # _P/_N, D_P/D_N, DP/DN, TXP/TXN, RXP/RXN, _DP/_DN, CLKP/CLKN
    (
        "p_n",
        re.compile(
            r"^(?P<pre>.+)(?P<pol>[PN])(?P<suf>\d*(?:_[A-Z0-9]+)?)$",
            re.I,
        ),
        "P",
        "N",
    ),
)

_USB_TOKEN_RE = re.compile(r"USB|SSTX|SSRX|OTG|HSDP|HSDM|(?:^|[_\-./])UD(?:[PMN+\-]|_[PN])", re.I)
_HUNDRED_OHM_TOKEN_RE = re.compile(
    r"ETH|RJ45|SATA|RGMII|SGMII|HDMI|PCIE|MIPI|LVDS|CSI|DSI|DDR|SERDES", re.I
)
# Bare USB 2.0 data pair names: "D" (from D+/D-), "DP/DM", "DP/DN", "D_P/D_N", "<prefix>_D".
_USB_DATA_PAIR_RE = re.compile(
    r"^(?:.*[_\-./])?U?D\d*$|^U?D[P+]/U?D[MN\-]$|^U?D_P/U?D_N$",
    re.I,
)
_USB_DP_SUFFIX_RE = re.compile(r"(?:^|[_\-./\d])U?D(?:_?P|_?PLUS|_?POS)\d*$", re.I)
_USB_DM_SUFFIX_RE = re.compile(r"(?:^|[_\-./\d])U?D(?:_?[MN]|_?MINUS|_?NEG)\d*$", re.I)
_USB_DPLUS_SUFFIX_RE = re.compile(r"(?:^|[_\-./\d])U?D\+(?:[_\-.]?\d+)?$", re.I)
_USB_DMINUS_SUFFIX_RE = re.compile(r"(?:^|[_\-./\d])U?D-(?:[_\-.]?\d+)?$", re.I)

# Component/footprint topology hints for non-regex differential pair & target-Z inference.
_USB_COMPONENT_RE = re.compile(
    r"USB|TYPE[\-_ ]?C|USBC|CH34[0-9]|CP210[0-9]|FT232|FT2232|FT4232|PL2303|"
    r"USBLC6|TUSB|FE1\.1|SL2\.1|GL850|VL817|TJA_NONE",
    re.I,
)
_TYPEC_COMPONENT_RE = re.compile(r"TYPE[\-_ ]?C|USB[\-_ ]?C\b", re.I)
_HUNDRED_OHM_COMPONENT_RE = re.compile(
    r"RJ45|HR911105|LAN87\d\d|W5500|RTL82\d\d|DP83848|ETH|HDMI|MIPI|LVDS|PCIE|SATA",
    re.I,
)
_TYPEC_AUX_NET_RE = re.compile(
    r"(?:^|[_\-.])(?:CC[12]|SBU[12]|VBUS|ID|SHIELD|SHELL)(?:$|[_\-.\d])",
    re.I,
)


def _effective_diff_families() -> tuple[tuple[str, re.Pattern[str], str, str], ...]:
    extra = get_ota_compiled("interfaces_and_nets").get("diff_families")
    return (*extra, *_DIFF_FAMILIES) if extra else _DIFF_FAMILIES


def _matches_usb_component(desc: str) -> bool:
    if _USB_COMPONENT_RE.search(desc):
        return True
    extra = get_ota_compiled("interfaces_and_nets").get("usb_component_patterns", ())
    return any(p.search(desc) for p in extra)


def _matches_typec_component(desc: str) -> bool:
    if _TYPEC_COMPONENT_RE.search(desc):
        return True
    extra = get_ota_compiled("interfaces_and_nets").get("typec_component_patterns", ())
    return any(p.search(desc) for p in extra)


def _matches_hundred_ohm_component(desc: str) -> bool:
    if _HUNDRED_OHM_COMPONENT_RE.search(desc):
        return True
    extra = get_ota_compiled("interfaces_and_nets").get("hundred_ohm_component_patterns", ())
    return any(p.search(desc) for p in extra)


# ---------------------------------------------------------------------------
# Analytical primitives
# ---------------------------------------------------------------------------
def _microstrip_air_ohm(u: float) -> float:
    """Zero-thickness Hammerstad-Jensen impedance in air, u = width / height."""
    f_u = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / u) ** 0.7528))
    return 60.0 * math.log(f_u / u + math.sqrt(1.0 + (2.0 / u) ** 2))


def _validate_positive(**values: float) -> None:
    for name, val in values.items():
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"{name} must be a finite positive number, got {val!r}.")


def etch_trapezoid_widths_mm(
    bottom_width_mm: float,
    t_mm: float,
    *,
    etch_factor: float | None = DEFAULT_ETCH_FACTOR,
    undercut_mm: float | None = None,
) -> tuple[float, float, float]:
    """Compute trapezoidal trace ``(w_top_mm, w_bottom_mm, w_eff_mm)`` after wet etching.

    In PCB fabrication, chemical etching narrows the top of the copper trace relative to
    its base: ``w_top = w_bottom - undercut`` where ``undercut = 2 * t / etch_factor``
    (e.g. for 1 oz = 35 um copper and ``etch_factor = 4.0``, total undercut is
    ``17.5 um ≈ 0.69 mil``, matching JLCPCB controlled-impedance manufacturing profiles).
    """
    _validate_positive(bottom_width_mm=bottom_width_mm)
    if not math.isfinite(t_mm) or t_mm < 0.0:
        raise ValueError(f"t_mm must be a finite non-negative number, got {t_mm!r}.")
    if undercut_mm is not None:
        if not math.isfinite(undercut_mm) or undercut_mm < 0.0:
            raise ValueError(f"undercut_mm must be non-negative, got {undercut_mm!r}.")
        delta = undercut_mm
    elif etch_factor is None or etch_factor <= 0.0 or t_mm <= 1.0e-9:
        delta = 0.0
    else:
        if not math.isfinite(etch_factor):
            raise ValueError(f"etch_factor must be finite, got {etch_factor!r}.")
        delta = 2.0 * t_mm / etch_factor
    # Clamp undercut so the top width never collapses below 25% of base width.
    delta = min(delta, 0.75 * bottom_width_mm)
    w_top = max(bottom_width_mm - delta, _MIN_WIDTH_MM)
    w_eff = 0.5 * (w_top + bottom_width_mm)
    return w_top, bottom_width_mm, w_eff


def _apply_soldermask_coating(
    z0_bare: float,
    eps_bare: float,
    h_mm: float,
    t_mm: float,
    er: float,
    *,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
) -> tuple[float, float]:
    """Bahl-Stuchly filling-factor perturbation for LPI solder mask over microstrip.

    Satisfies both physical limits:
    - ``c1 = c2 = 0`` or ``soldermask_er = 1`` -> exact bare microstrip.
    - ``c1, c2 -> inf`` with ``soldermask_er = er`` -> homogeneous embedded line (``eps -> er``).
    """
    _validate_positive(soldermask_er=soldermask_er)
    if not math.isfinite(c1_mm) or c1_mm < 0.0 or not math.isfinite(c2_mm) or c2_mm < 0.0:
        raise ValueError(
            f"Solder mask thicknesses must be non-negative, got c1={c1_mm!r}, c2={c2_mm!r}."
        )
    if (c1_mm <= 1.0e-9 and c2_mm <= 1.0e-9) or abs(soldermask_er - 1.0) <= 1.0e-9:
        return z0_bare, eps_bare
    q_sub = (eps_bare - 1.0) / (er - 1.0) if abs(er - 1.0) > 1.0e-9 else 0.5
    q_sub = min(max(q_sub, 0.0), 1.0)
    # Only count the sidewall immersed in the mask above the substrate.
    # The top overcoat is already in c2. Avoid a finite jump at zero coating.
    c_eff = 0.5 * (c1_mm + c2_mm) + 0.35 * min(t_mm, c1_mm)
    f_sm = 1.0 - math.exp(-_SOLDERMASK_FILL_ALPHA * c_eff / h_mm)
    eps_coated = eps_bare + (1.0 - q_sub) * (soldermask_er - 1.0) * f_sm
    z0_coated = z0_bare * math.sqrt(eps_bare / eps_coated)
    return z0_coated, eps_coated


def microstrip_z0_ohm(
    w_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
    *,
    include_soldermask: bool = False,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    soldermask_c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    soldermask_c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
    etch_factor: float | None = None,
) -> tuple[float, float]:
    """Hammerstad-Jensen microstrip ``(z0_ohm, eps_eff)`` with optional solder mask & etchback."""
    _validate_positive(w_mm=w_mm, h_mm=h_mm, er=er)
    if not math.isfinite(t_mm) or t_mm < 0.0:
        raise ValueError(f"t_mm must be a finite non-negative number, got {t_mm!r}.")

    w_nominal = w_mm
    if etch_factor is not None and etch_factor > 0.0 and t_mm > 1.0e-9:
        _, _, w_nominal = etch_trapezoid_widths_mm(w_mm, t_mm, etch_factor=etch_factor)

    if er < 1:
        raise ValueError("Microstrip relative permittivity must be at least one.")
    # Hammerstad-Jensen thickness correction. Air and the mixed dielectric
    # have different effective widths. The impedance ratio below also
    # corrects propagation delay, including the isolated CPWG limit.
    u = u_air = w_nominal / h_mm
    if t_mm > 1e-9:
        tau = t_mm / h_mm
        du = tau / math.pi * math.log1p(
            4.0 * math.e / tau * math.tanh(math.sqrt(6.517 * u)) ** 2
        )
        u_air += du
        q = math.exp(-math.sqrt(er - 1))
        u += du / 2 * (1 + 2 * q / (1 + q * q))

    a = (
        1.0
        + math.log((u**4 + (u / 52.0) ** 2) / (u**4 + 0.432)) / 49.0
        + math.log(1.0 + (u / 18.1) ** 3) / 18.7
    )
    b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    eps_eff = (er + 1.0) / 2.0 + (er - 1.0) / 2.0 * (1.0 + 10.0 / u) ** (-a * b)

    z_mixed = _microstrip_air_ohm(u)
    z0_bare = z_mixed / math.sqrt(eps_eff)
    if u_air != u:
        eps_eff = max(1.0, eps_eff * (_microstrip_air_ohm(u_air) / z_mixed) ** 2)
    if not include_soldermask:
        return z0_bare, eps_eff
    return _apply_soldermask_coating(
        z0_bare,
        eps_eff,
        h_mm,
        t_mm,
        er,
        soldermask_er=soldermask_er,
        c1_mm=soldermask_c1_mm,
        c2_mm=soldermask_c2_mm,
    )


def coated_microstrip_z0_ohm(
    w_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
    *,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
    etch_factor: float | None = DEFAULT_ETCH_FACTOR,
) -> tuple[float, float]:
    """JLCPCB coated surface microstrip ``(z0_ohm, eps_eff)`` with LPI solder mask & etchback."""
    return microstrip_z0_ohm(
        w_mm,
        h_mm,
        t_mm,
        er,
        include_soldermask=True,
        soldermask_er=soldermask_er,
        soldermask_c1_mm=c1_mm,
        soldermask_c2_mm=c2_mm,
        etch_factor=etch_factor,
    )


def _symmetric_stripline_z0(w_mm: float, b_mm: float, t_mm: float, er: float) -> float:
    """Wheeler / Wadell finite-thickness centered stripline impedance."""
    if t_mm >= b_mm:
        raise ValueError("Stripline copper thickness must be smaller than plane spacing b.")
    x = t_mm / b_mm
    bt = b_mm - t_mm
    w_over_bt = w_mm / bt
    if x <= 1.0e-9:
        dw_over_bt = 0.0
    else:
        m_exp = 2.0 / (1.0 + (2.0 / 3.0) * x / (1.0 - x))
        inner = (x / (2.0 - x)) ** 2 + (0.0796 * x / (w_mm / b_mm + 1.1 * x)) ** m_exp
        dw_over_bt = x / (math.pi * (1.0 - x)) * (1.0 - 0.5 * math.log(inner))
    ratio = max(w_over_bt + dw_over_bt, 1.0e-6)
    inv = 1.0 / ratio
    k8 = (8.0 / math.pi) * inv
    arg = 1.0 + (4.0 / math.pi) * inv * (k8 + math.sqrt(k8 * k8 + 6.27))
    return 30.0 / math.sqrt(er) * math.log(arg)


def stripline_z0_ohm(
    w_mm: float,
    b_mm: float,
    t_mm: float,
    er: float = 4.2,
    h1_mm: float | None = None,
    *,
    etch_factor: float | None = None,
) -> tuple[float, float]:
    """Homogeneous stripline ``(z0_ohm, eps_eff=er)``.

    Symmetric when ``h1_mm is None`` (``b = 2 h + t``). Otherwise ``h1_mm`` is the
    dielectric to the nearer plane and ``h2 = b - t - h1`` to the farther plane; the
    offset impedance is the Cohn / Wadell parallel combination of the symmetric
    striplines with spacings ``b1 = 2 h1 + t`` and ``b2 = 2 h2 + t``.
    """
    _validate_positive(w_mm=w_mm, b_mm=b_mm, er=er)
    if not math.isfinite(t_mm) or t_mm < 0.0 or t_mm >= b_mm:
        raise ValueError(f"t_mm must satisfy 0 <= t < b, got t={t_mm!r}, b={b_mm!r}.")

    w_nominal = w_mm
    if etch_factor is not None and etch_factor > 0.0 and t_mm > 1.0e-9:
        _, _, w_nominal = etch_trapezoid_widths_mm(w_mm, t_mm, etch_factor=etch_factor)

    if h1_mm is None:
        return _symmetric_stripline_z0(w_nominal, b_mm, t_mm, er), float(er)

    h2_mm = b_mm - t_mm - h1_mm
    if h1_mm <= 0.0 or h2_mm <= 0.0:
        raise ValueError(
            f"Asymmetric stripline requires 0 < h1 < b - t, got h1={h1_mm!r}, b={b_mm!r}."
        )
    z1 = _symmetric_stripline_z0(w_nominal, 2.0 * h1_mm + t_mm, t_mm, er)
    z2 = _symmetric_stripline_z0(w_nominal, 2.0 * h2_mm + t_mm, t_mm, er)
    return 2.0 * z1 * z2 / (z1 + z2), float(er)


def _agm_elliptic_k_ratio(k: float) -> float:
    """Exact ``K(k) / K'(k)`` complete elliptic integral ratio via arithmetic-geometric mean."""
    k_clamped = max(min(k, 1.0 - 1.0e-15), 1.0e-15)
    kp = math.sqrt(max(1.0 - k_clamped * k_clamped, 1.0e-30))

    def _agm(a: float, b: float) -> float:
        for _ in range(30):
            an = 0.5 * (a + b)
            bn = math.sqrt(a * b)
            if abs(an - bn) <= 1.0e-15 * an:
                return an
            a, b = an, bn
        return 0.5 * (a + b)

    return _agm(1.0, k_clamped) / _agm(1.0, kp)


def cpwg_z0_ohm(
    w_mm: float,
    g_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
    *,
    embedded: bool = False,
    b_mm: float | None = None,
    h1_mm: float | None = None,
    include_soldermask: bool = False,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
    etch_factor: float | None = None,
) -> tuple[float, float]:
    """Coplanar Waveguide with Ground (CPWG) ``(z0_ohm, eps_eff)``.

    Models both surface CPWG (``embedded=False``, with optional solder mask coating)
    and embedded/inner CPWG (``embedded=True``, stripline with coplanar ground).
    Uses ground-shielded Ghione-Naldi conformal mapping (exact AGM elliptic integrals)
    combined with partial capacitance and copper sidewall capacitance so that:
    - ``z0_cpwg(g) < z0_microstrip/stripline`` strictly for all finite ``g > 0``,
    - ``z0_cpwg(g)`` increases monotonically with ``g`` and converges smoothly to the
      unbounded microstrip / coated microstrip / stripline limit as ``g -> inf``.
    """
    _validate_positive(w_mm=w_mm, g_mm=g_mm, h_mm=h_mm, er=er)
    if not math.isfinite(t_mm) or t_mm < 0.0:
        raise ValueError(f"t_mm must be a finite non-negative number, got {t_mm!r}.")

    w_nominal = w_mm
    if etch_factor is not None and etch_factor > 0.0 and t_mm > 1.0e-9:
        _, _, w_nominal = etch_trapezoid_widths_mm(w_mm, t_mm, etch_factor=etch_factor)

    if embedded:
        b_val = b_mm if b_mm is not None else 2.0 * h_mm + t_mm
        z_base, eps_base = stripline_z0_ohm(w_nominal, b_val, t_mm, er, h1_mm)
        z_air_base = z_base * math.sqrt(eps_base)
        h_eff = min(h1_mm, b_val - t_mm - h1_mm) if h1_mm is not None else 0.5 * (b_val - t_mm)
    else:
        z_bare, eps_bare = microstrip_z0_ohm(w_nominal, h_mm, t_mm, er)
        z_air_base = z_bare * math.sqrt(eps_bare)
        if include_soldermask:
            z_base, eps_base = _apply_soldermask_coating(
                z_bare,
                eps_bare,
                h_mm,
                t_mm,
                er,
                soldermask_er=soldermask_er,
                c1_mm=c1_mm,
                c2_mm=c2_mm,
            )
        else:
            z_base, eps_base = z_bare, eps_bare
        h_eff = h_mm

    c_base_air = 1.0 / (SPEED_OF_LIGHT_M_S * z_air_base)
    c_base_diel = eps_base * c_base_air

    # The isolated line already includes the thickness-dependent effective width.
    # Use physical edges here. Narrowing the slot a second time exaggerates both
    # the incremental fringing field and the facing-wall capacitance.
    k1_inf = math.tanh(math.pi * w_nominal / (4.0 * h_eff))
    k1 = k1_inf / math.tanh(math.pi * (w_nominal + 2.0 * g_mm) / (4.0 * h_eff))
    dr = max(_agm_elliptic_k_ratio(k1) - _agm_elliptic_k_ratio(k1_inf), 0.0)

    # First image of a line charge above the backing plane. The lateral field
    # scales as 1/g - g/(g² + 4h²), approaching the parallel-wall limit for g << h.
    screen = 1.0 / (1.0 + (g_mm / (2.0 * h_eff)) ** 2)
    c_side_air = 2.0 * VACUUM_PERMITTIVITY_F_M * (t_mm / g_mm) * screen
    dc_air = 4.0 * VACUUM_PERMITTIVITY_F_M * dr + c_side_air

    if embedded:
        dc_diel = er * dc_air
    else:
        if include_soldermask and (c1_mm > 1.0e-9 or c2_mm > 1.0e-9):
            f_slot = -math.expm1(-1.5 * (c1_mm + min(t_mm, c2_mm)) / max(g_mm, _MIN_WIDTH_MM))
            eps_slot = 1.0 + (soldermask_er - 1.0) * f_slot
        else:
            eps_slot = 1.0
        dc_diel = 2.0 * VACUUM_PERMITTIVITY_F_M * ((eps_slot + er) * dr) + eps_slot * c_side_air

    c_air = c_base_air + dc_air
    c_diel = c_base_diel + dc_diel
    eps_eff = c_diel / c_air
    z0 = 1.0 / (SPEED_OF_LIGHT_M_S * math.sqrt(c_air * c_diel))
    return z0, eps_eff


def _microstrip_coupling_factor(
    s_mm: float,
    h_mm: float,
    *,
    include_soldermask: bool = False,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c3_mm: float = DEFAULT_SOLDERMASK_C3_MM,
) -> float:
    k_base = 0.48 * math.exp(-0.96 * s_mm / h_mm)
    if not include_soldermask or c3_mm <= 1.0e-9 or abs(soldermask_er - 1.0) <= 1.0e-9:
        return k_base
    f_gap = 1.0 - math.exp(-c3_mm / max(s_mm, _MIN_WIDTH_MM))
    return min(k_base * (1.0 + _SOLDERMASK_GAP_BOOST * (soldermask_er - 1.0) * f_gap), 0.95)


def edge_coupled_diff_impedance(
    w_mm: float,
    s_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
    *,
    topology: str = "microstrip",
    b_mm: float | None = None,
    h1_mm: float | None = None,
    include_soldermask: bool = False,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
    c3_mm: float = DEFAULT_SOLDERMASK_C3_MM,
    etch_factor: float | None = None,
) -> tuple[float, float, float, float]:
    """Edge-coupled pair ``(z_even_ohm, z_odd_ohm, z_diff_ohm, eps_eff)``.

    ``topology`` is ``"microstrip"``, ``"coated_microstrip"``, ``"stripline"``, or
    ``"asymmetric_stripline"``. For stripline, ``b_mm`` defaults to ``2 h + t``
    (symmetric) and ``h1_mm`` selects an offset geometry. Guarantees
    ``z_odd < z0 < z_even`` and ``z_diff -> 2 z0`` monotonically as ``s`` grows.
    """
    if not math.isfinite(s_mm) or s_mm < 0.0:
        raise ValueError(f"s_mm must be a finite non-negative number, got {s_mm!r}.")
    topo = topology.strip().lower()
    if topo in {"microstrip", "coated_microstrip"}:
        use_sm = include_soldermask or (topo == "coated_microstrip")
        ef = (
            etch_factor
            if etch_factor is not None
            else (DEFAULT_ETCH_FACTOR if topo == "coated_microstrip" else None)
        )
        z0, eps_eff = microstrip_z0_ohm(
            w_mm,
            h_mm,
            t_mm,
            er,
            include_soldermask=use_sm,
            soldermask_er=soldermask_er,
            soldermask_c1_mm=c1_mm,
            soldermask_c2_mm=c2_mm,
            etch_factor=ef,
        )
        k_c = _microstrip_coupling_factor(
            s_mm,
            h_mm,
            include_soldermask=use_sm,
            soldermask_er=soldermask_er,
            c3_mm=c3_mm,
        )
    elif topo in {"stripline", "asymmetric_stripline"}:
        _validate_positive(h_mm=h_mm)
        b_val = b_mm if b_mm is not None else 2.0 * h_mm + t_mm
        z0, eps_eff = stripline_z0_ohm(w_mm, b_val, t_mm, er, h1_mm, etch_factor=etch_factor)
        k_c = 0.347 * math.exp(-2.9 * s_mm / b_val)
    else:
        raise ValueError(f"Unsupported topology {topology!r}.")
    z_odd = z0 * (1.0 - k_c)
    z_even = z0 * z0 / z_odd
    return z_even, z_odd, 2.0 * z_odd, eps_eff


def cpwg_diff_impedance(
    w_mm: float,
    s_mm: float,
    g_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
    *,
    embedded: bool = False,
    b_mm: float | None = None,
    h1_mm: float | None = None,
    include_soldermask: bool = False,
    soldermask_er: float = DEFAULT_SOLDERMASK_ER,
    c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
    c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
    c3_mm: float = DEFAULT_SOLDERMASK_C3_MM,
    etch_factor: float | None = None,
) -> tuple[float, float, float, float]:
    """Edge-coupled differential CPWG ``(z_even_ohm, z_odd_ohm, z_diff_ohm, eps_eff)``.

    Uses single-line ``cpwg_z0_ohm`` for the ground-loaded baseline and attenuates the
    inter-trace coupling factor smoothly when the lateral coplanar ground gap ``g_mm``
    is tight. Converges monotonically to ``edge_coupled_diff_impedance`` as ``g_mm -> inf``.
    """
    if not math.isfinite(s_mm) or s_mm < 0.0:
        raise ValueError(f"s_mm must be a finite non-negative number, got {s_mm!r}.")
    z0, eps_eff = cpwg_z0_ohm(
        w_mm,
        g_mm,
        h_mm,
        t_mm,
        er,
        embedded=embedded,
        b_mm=b_mm,
        h1_mm=h1_mm,
        include_soldermask=include_soldermask,
        soldermask_er=soldermask_er,
        c1_mm=c1_mm,
        c2_mm=c2_mm,
        etch_factor=etch_factor,
    )
    if embedded:
        b_val = b_mm if b_mm is not None else 2.0 * h_mm + t_mm
        z_base, _ = stripline_z0_ohm(w_mm, b_val, t_mm, er, h1_mm, etch_factor=etch_factor)
        k_base = 0.347 * math.exp(-2.9 * s_mm / b_val)
    else:
        z_base, _ = microstrip_z0_ohm(
            w_mm,
            h_mm,
            t_mm,
            er,
            include_soldermask=include_soldermask,
            soldermask_er=soldermask_er,
            soldermask_c1_mm=c1_mm,
            soldermask_c2_mm=c2_mm,
            etch_factor=etch_factor,
        )
        k_base = _microstrip_coupling_factor(
            s_mm,
            h_mm,
            include_soldermask=include_soldermask,
            soldermask_er=soldermask_er,
            c3_mm=c3_mm,
        )
    # Add the same coplanar shunt loading to the isolated and odd-mode lines.
    # Independent gap corrections can otherwise overshoot the unbounded pair.
    extra_admittance = 1.0 / z0 - 1.0 / z_base
    z_odd = 1.0 / (1.0 / (z_base * (1.0 - k_base)) + extra_admittance)
    z_even = z0 * z0 / z_odd
    return z_even, z_odd, 2.0 * z_odd, eps_eff


def solve_width_for_impedance(
    z_of_width: Callable[[float], float],
    target_ohm: float,
    *,
    w_min_mm: float = 0.05,
    w_max_mm: float = 3.0,
    iterations: int = 60,
) -> float | None:
    """Bisect the trace width whose impedance equals ``target_ohm``.

    ``z_of_width`` must be monotonically decreasing in width (true for microstrip,
    stripline and edge-coupled pairs at fixed gap). Returns ``None`` when the target is
    outside the reachable range ``[z(w_max), z(w_min)]``.
    """
    if not math.isfinite(target_ohm) or target_ohm <= 0.0:
        return None
    try:
        z_lo_w = z_of_width(w_min_mm)
        z_hi_w = z_of_width(w_max_mm)
    except ValueError:
        return None
    if not (z_hi_w <= target_ohm <= z_lo_w):
        return None
    lo, hi = w_min_mm, w_max_mm
    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        if z_of_width(mid) > target_ohm:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def suggest_se_width_mm(geom: LayerTransmissionGeometry, target_ohm: float) -> float | None:
    """Trace width (mm) on ``geom`` that hits ``target_ohm`` single-ended impedance."""
    return solve_width_for_impedance(lambda w: geom.z0(w)[0], target_ohm)


def suggest_diff_width_mm(
    geom: LayerTransmissionGeometry, target_diff_ohm: float, gap_mm: float
) -> float | None:
    """Trace width (mm) at fixed ``gap_mm`` that hits ``target_diff_ohm``."""
    return solve_width_for_impedance(
        lambda w: geom.coupled(w, max(gap_mm, 0.0))[2], target_diff_ohm
    )


def propagation_delay_ps(length_mm: float, eps_eff: float) -> float:
    """Exact TEM / quasi-TEM propagation delay ``length / (c / sqrt(eps_eff))`` in ps."""
    if eps_eff <= 0.0 or not math.isfinite(eps_eff):
        raise ValueError(f"eps_eff must be positive, got {eps_eff!r}.")
    return (length_mm * 1.0e-3) / (SPEED_OF_LIGHT_M_S / math.sqrt(eps_eff)) * 1.0e12


# ---------------------------------------------------------------------------
# JLC Impedance Calculator ("阻抗计算神器")
# ---------------------------------------------------------------------------
def _load_stackup_presets_module() -> Any:
    """Lazy import of ``eprjphys.core.stackup_presets`` (legal core -> solvers DAG)."""
    from eprjphys.core import stackup_presets

    return stackup_presets


@dataclass(frozen=True, slots=True)
class JlcImpedanceResult:
    """Forward or inverse-width result from the built-in JLC Impedance Calculator."""

    # microstrip | coated_microstrip | stripline | asymmetric_stripline | cpwg | embedded_cpwg
    structure: str
    mode: str  # "single_ended" | "differential"
    z0_ohm: float
    z_diff_ohm: float | None
    z_even_ohm: float | None
    z_odd_ohm: float | None
    eps_eff: float
    delay_ps_per_mm: float
    width_mm: float
    width_mil: float
    top_width_mm: float
    spacing_mm: float | None
    coplanar_gap_mm: float | None
    dielectric_h_mm: float
    copper_t_mm: float
    er: float
    include_soldermask: bool
    preset_id: str | None = None
    signal_layer: str | None = None
    reference_layers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "structure": self.structure,
            "mode": self.mode,
            "z0_ohm": quantize_float(self.z0_ohm, _PREC_OHM),
            "z_diff_ohm": quantize_float(self.z_diff_ohm, _PREC_OHM),
            "z_even_ohm": quantize_float(self.z_even_ohm, _PREC_OHM),
            "z_odd_ohm": quantize_float(self.z_odd_ohm, _PREC_OHM),
            "eps_eff": quantize_float(self.eps_eff, 4),
            "delay_ps_per_mm": quantize_float(self.delay_ps_per_mm, _PREC_PS),
            "width_mm": quantize_float(self.width_mm, 4),
            "width_mil": quantize_float(self.width_mil, 3),
            "top_width_mm": quantize_float(self.top_width_mm, 4),
            "spacing_mm": quantize_float(self.spacing_mm, 4),
            "coplanar_gap_mm": quantize_float(self.coplanar_gap_mm, 4),
            "dielectric_h_mm": quantize_float(self.dielectric_h_mm, 4),
            "copper_t_mm": quantize_float(self.copper_t_mm, 4),
            "er": quantize_float(self.er, 3),
            "include_soldermask": bool(self.include_soldermask),
            "preset_id": self.preset_id,
            "signal_layer": self.signal_layer,
            "reference_layers": list(self.reference_layers),
        }
        compacted = compact_value(
            payload,
            keep_keys=frozenset({"structure", "mode", "z0_ohm", "width_mm", "width_mil"}),
        )
        assert isinstance(compacted, dict)
        return compacted


def _resolve_preset_layer_params(
    preset_id: str,
    signal_layer: str | int,
) -> tuple[LayerTransmissionGeometry, str, float, float, float, float]:
    """Resolve a JLC preset + signal layer selector into geometry and solder mask specs."""
    sp = _load_stackup_presets_module()
    preset = sp.get_stackup_preset(preset_id)
    ordered = list(preset.layers)
    copper = [ly for ly in ordered if ly.kind == "copper"]
    if not copper:
        raise ValueError(f"Stackup preset {preset.id!r} has no copper layers.")

    target_layer_name: str
    if isinstance(signal_layer, int):
        if not 1 <= signal_layer <= len(copper):
            raise ValueError(
                f"signal_layer={signal_layer} out of range for {preset.id} ({len(copper)} layers)."
            )
        target_layer_name = copper[signal_layer - 1].name
    else:
        raw = signal_layer.strip()
        by_upper = {ly.name.upper(): ly.name for ly in copper}
        if raw.upper() in by_upper:
            target_layer_name = by_upper[raw.upper()]
        elif raw.upper() in {"TOP", "TOPLAYER", "F.CU", "L1"}:
            target_layer_name = copper[0].name
        elif raw.upper() in {"BOTTOM", "BOTTOMLAYER", "B.CU"}:
            target_layer_name = copper[-1].name
        elif raw.upper().startswith("L") and raw[1:].isdigit():
            idx = int(raw[1:])
            if not 1 <= idx <= len(copper):
                raise ValueError(
                    f"signal_layer={signal_layer!r} out of range for {preset.id} "
                    f"({len(copper)} layers)."
                )
            target_layer_name = copper[idx - 1].name
        else:
            raise ValueError(
                f"Unknown signal_layer={signal_layer!r} for preset {preset.id!r} "
                f"(available: {[ly.name for ly in copper]})."
            )

    tmp_board = BoardGeometry(name=preset.id, stackup=ordered)
    geom = _resolve_layer_transmission_geometry(tmp_board, target_layer_name, default_er=4.2)
    return (
        geom,
        preset.id,
        float(preset.soldermask_er),
        float(preset.soldermask_over_substrate_mm),
        float(preset.soldermask_over_trace_mm),
        float(preset.soldermask_between_traces_mm),
    )


def calculate_jlc_impedance(
    *,
    width_mm: float,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    preset_id: str | None = None,
    signal_layer: str | int = 1,
    topology: str | None = None,
    h_mm: float | None = None,
    h2_mm: float | None = None,
    t_mm: float | None = None,
    er: float | None = None,
    include_soldermask: bool = True,
    soldermask_er: float | None = None,
    c1_mm: float | None = None,
    c2_mm: float | None = None,
    c3_mm: float | None = None,
    etch_factor: float | None = DEFAULT_ETCH_FACTOR,
) -> JlcImpedanceResult:
    """Built-in JLCPCB Impedance Calculator (forward Z0 / Zdiff solver).

    Accepts either a JLCPCB stackup ``preset_id`` (from ``eprjphys.core.stackup_presets``)
    plus ``signal_layer`` (1-based index or layer name), OR explicit dielectric height
    ``h_mm`` (and optional ``h2_mm`` for stripline), copper thickness ``t_mm`` and ``er``.
    Models solder mask coating (``Er=3.8, C1=1.2mil, C2=0.6mil, C3=1.2mil``), trapezoidal
    etchback, coated microstrip, symmetric/asymmetric stripline, and surface/embedded CPWG
    for both single-ended and edge-coupled differential lines.
    """
    _validate_positive(width_mm=width_mm)
    resolved_preset_id: str | None = None
    resolved_layer: str | None = None
    ref_layers: tuple[str, ...] = ()

    sm_er = DEFAULT_SOLDERMASK_ER
    sm_c1 = DEFAULT_SOLDERMASK_C1_MM
    sm_c2 = DEFAULT_SOLDERMASK_C2_MM
    sm_c3 = DEFAULT_SOLDERMASK_C3_MM

    if preset_id is not None:
        geom, resolved_preset_id, p_er, p_c1, p_c2, p_c3 = _resolve_preset_layer_params(
            preset_id, signal_layer
        )
        resolved_layer = geom.layer
        ref_layers = geom.reference_layers
        sm_er, sm_c1, sm_c2, sm_c3 = p_er, p_c1, p_c2, p_c3
        h_val = h_mm if h_mm is not None else geom.h_mm
        h2_val = h2_mm if h2_mm is not None else geom.h2_mm
        t_val = t_mm if t_mm is not None else geom.t_mm
        er_val = er if er is not None else geom.er
        base_topo = geom.topology
    else:
        if h_mm is None:
            raise ValueError("Either preset_id or explicit h_mm must be provided.")
        h_val = h_mm
        h2_val = h2_mm
        t_val = t_mm if t_mm is not None else DEFAULT_COPPER_THICKNESS_MM
        er_val = er if er is not None else 4.2
        if h2_val is not None:
            h_lo, h_hi = min(h_val, h2_val), max(h_val, h2_val)
            base_topo = (
                "stripline"
                if (h_hi - h_lo) <= _SYMMETRY_REL_TOL * h_hi
                else "asymmetric_stripline"
            )
        else:
            base_topo = "microstrip"

    if soldermask_er is not None:
        sm_er = soldermask_er
    if c1_mm is not None:
        sm_c1 = c1_mm
    if c2_mm is not None:
        sm_c2 = c2_mm
    if c3_mm is not None:
        sm_c3 = c3_mm

    if topology is not None:
        topo_norm = topology.strip().lower()
    elif coplanar_gap_mm is not None:
        is_inner = base_topo in {"stripline", "asymmetric_stripline"}
        topo_norm = "embedded_cpwg" if is_inner else "cpwg"
    elif base_topo == "microstrip":
        topo_norm = "coated_microstrip" if include_soldermask else "microstrip"
    else:
        topo_norm = base_topo

    is_embedded = topo_norm in {"stripline", "asymmetric_stripline", "embedded_cpwg"}
    is_cpwg = topo_norm in {"cpwg", "embedded_cpwg"}
    if is_cpwg and coplanar_gap_mm is None:
        raise ValueError("coplanar_gap_mm is required for CPWG topologies.")

    b_val: float | None = None
    h1_val: float | None = None
    if is_embedded:
        h_far = h2_val if h2_val is not None else h_val
        h1_val = min(h_val, h_far)
        b_val = h_val + h_far + t_val
        if topo_norm == "stripline" and abs(h_far - h_val) <= _SYMMETRY_REL_TOL * max(h_val, h_far):
            h1_val = None

    use_sm = include_soldermask and not is_embedded
    w_top, _, _ = etch_trapezoid_widths_mm(width_mm, t_val, etch_factor=etch_factor)

    if is_cpwg:
        assert coplanar_gap_mm is not None
        z0, eps_eff = cpwg_z0_ohm(
            width_mm,
            coplanar_gap_mm,
            h_val,
            t_val,
            er_val,
            embedded=is_embedded,
            b_mm=b_val,
            h1_mm=h1_val,
            include_soldermask=use_sm,
            soldermask_er=sm_er,
            c1_mm=sm_c1,
            c2_mm=sm_c2,
            etch_factor=etch_factor,
        )
        if spacing_mm is not None:
            z_even, z_odd, z_diff, eps_eff = cpwg_diff_impedance(
                width_mm,
                spacing_mm,
                coplanar_gap_mm,
                h_val,
                t_val,
                er_val,
                embedded=is_embedded,
                b_mm=b_val,
                h1_mm=h1_val,
                include_soldermask=use_sm,
                soldermask_er=sm_er,
                c1_mm=sm_c1,
                c2_mm=sm_c2,
                c3_mm=sm_c3,
                etch_factor=etch_factor,
            )
            mode = "differential"
        else:
            z_even = z_odd = z_diff = None
            mode = "single_ended"
    elif is_embedded:
        assert b_val is not None
        z0, eps_eff = stripline_z0_ohm(
            width_mm, b_val, t_val, er_val, h1_val, etch_factor=etch_factor
        )
        if spacing_mm is not None:
            z_even, z_odd, z_diff, eps_eff = edge_coupled_diff_impedance(
                width_mm,
                spacing_mm,
                h_val,
                t_val,
                er_val,
                topology="asymmetric_stripline" if h1_val is not None else "stripline",
                b_mm=b_val,
                h1_mm=h1_val,
                etch_factor=etch_factor,
            )
            mode = "differential"
        else:
            z_even = z_odd = z_diff = None
            mode = "single_ended"
    elif topo_norm in {"microstrip", "coated_microstrip"}:
        use_sm = include_soldermask and (topo_norm == "coated_microstrip" or topology is None)
        z0, eps_eff = microstrip_z0_ohm(
            width_mm,
            h_val,
            t_val,
            er_val,
            include_soldermask=use_sm,
            soldermask_er=sm_er,
            soldermask_c1_mm=sm_c1,
            soldermask_c2_mm=sm_c2,
            etch_factor=etch_factor,
        )
        if spacing_mm is not None:
            z_even, z_odd, z_diff, eps_eff = edge_coupled_diff_impedance(
                width_mm,
                spacing_mm,
                h_val,
                t_val,
                er_val,
                topology="microstrip",
                include_soldermask=use_sm,
                soldermask_er=sm_er,
                c1_mm=sm_c1,
                c2_mm=sm_c2,
                c3_mm=sm_c3,
                etch_factor=etch_factor,
            )
            mode = "differential"
        else:
            z_even = z_odd = z_diff = None
            mode = "single_ended"
    else:
        raise ValueError(f"Unsupported JLC impedance topology {topology!r}.")

    return JlcImpedanceResult(
        structure=topo_norm,
        mode=mode,
        z0_ohm=z0,
        z_diff_ohm=z_diff,
        z_even_ohm=z_even,
        z_odd_ohm=z_odd,
        eps_eff=eps_eff,
        delay_ps_per_mm=propagation_delay_ps(1.0, eps_eff),
        width_mm=width_mm,
        width_mil=width_mm / MIL_TO_MM,
        top_width_mm=w_top,
        spacing_mm=spacing_mm,
        coplanar_gap_mm=coplanar_gap_mm,
        dielectric_h_mm=h_val,
        copper_t_mm=t_val,
        er=er_val,
        include_soldermask=use_sm,
        preset_id=resolved_preset_id,
        signal_layer=resolved_layer,
        reference_layers=ref_layers,
    )


def solve_jlc_trace_width(
    *,
    target_ohm: float,
    differential: bool = False,
    spacing_mm: float | None = None,
    coplanar_gap_mm: float | None = None,
    preset_id: str | None = None,
    signal_layer: str | int = 1,
    topology: str | None = None,
    h_mm: float | None = None,
    h2_mm: float | None = None,
    t_mm: float | None = None,
    er: float | None = None,
    include_soldermask: bool = True,
    soldermask_er: float | None = None,
    c1_mm: float | None = None,
    c2_mm: float | None = None,
    c3_mm: float | None = None,
    etch_factor: float | None = DEFAULT_ETCH_FACTOR,
    w_min_mm: float = 0.05,
    w_max_mm: float = 5.0,
) -> JlcImpedanceResult | None:
    """Inverse trace-width synthesis matching JLCPCB's Impedance Calculator.

    Bisects ``width_mm`` in ``[w_min_mm, w_max_mm]`` to hit ``target_ohm`` (single-ended
    ``z0_ohm`` or differential ``z_diff_ohm`` when ``differential=True`` or ``spacing_mm``
    is provided). Returns ``None`` if the target impedance is unreachable in the width range.
    """
    is_diff = differential or (spacing_mm is not None)
    if is_diff and spacing_mm is None:
        raise ValueError("spacing_mm is required when solving for differential impedance.")

    def _eval(w: float) -> float:
        res = calculate_jlc_impedance(
            width_mm=w,
            spacing_mm=spacing_mm if is_diff else None,
            coplanar_gap_mm=coplanar_gap_mm,
            preset_id=preset_id,
            signal_layer=signal_layer,
            topology=topology,
            h_mm=h_mm,
            h2_mm=h2_mm,
            t_mm=t_mm,
            er=er,
            include_soldermask=include_soldermask,
            soldermask_er=soldermask_er,
            c1_mm=c1_mm,
            c2_mm=c2_mm,
            c3_mm=c3_mm,
            etch_factor=etch_factor,
        )
        if is_diff:
            assert res.z_diff_ohm is not None
            return res.z_diff_ohm
        return res.z0_ohm

    solved_w = solve_width_for_impedance(
        _eval, target_ohm, w_min_mm=w_min_mm, w_max_mm=w_max_mm
    )
    if solved_w is None:
        return None
    return calculate_jlc_impedance(
        width_mm=solved_w,
        spacing_mm=spacing_mm if is_diff else None,
        coplanar_gap_mm=coplanar_gap_mm,
        preset_id=preset_id,
        signal_layer=signal_layer,
        topology=topology,
        h_mm=h_mm,
        h2_mm=h2_mm,
        t_mm=t_mm,
        er=er,
        include_soldermask=include_soldermask,
        soldermask_er=soldermask_er,
        c1_mm=c1_mm,
        c2_mm=c2_mm,
        c3_mm=c3_mm,
        etch_factor=etch_factor,
    )


# ---------------------------------------------------------------------------
# Stackup extraction
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LayerTransmissionGeometry:
    """Quasi-static cross-section inferred for one copper signal layer."""

    layer: str
    topology: str  # "microstrip" | "stripline" | "asymmetric_stripline"
    t_mm: float
    h_mm: float
    er: float
    b_mm: float | None = None
    h1_mm: float | None = None
    h2_mm: float | None = None
    reference_layers: tuple[str, ...] = ()
    inferred: bool = False
    note: str = ""
    include_soldermask: bool = False
    soldermask_er: float = DEFAULT_SOLDERMASK_ER
    soldermask_c1_mm: float = DEFAULT_SOLDERMASK_C1_MM
    soldermask_c2_mm: float = DEFAULT_SOLDERMASK_C2_MM
    soldermask_c3_mm: float = DEFAULT_SOLDERMASK_C3_MM
    etch_factor: float | None = None

    def z0(
        self,
        width_mm: float,
        *,
        coplanar_gap_mm: float | None = None,
    ) -> tuple[float, float]:
        w = max(width_mm, _MIN_WIDTH_MM)
        is_embedded = self.topology in {"stripline", "asymmetric_stripline"}
        h1 = self.h1_mm if self.topology == "asymmetric_stripline" else None
        if coplanar_gap_mm is not None:
            return cpwg_z0_ohm(
                w,
                coplanar_gap_mm,
                self.h_mm,
                self.t_mm,
                self.er,
                embedded=is_embedded,
                b_mm=self.b_mm,
                h1_mm=h1,
                include_soldermask=self.include_soldermask and not is_embedded,
                soldermask_er=self.soldermask_er,
                c1_mm=self.soldermask_c1_mm,
                c2_mm=self.soldermask_c2_mm,
                etch_factor=self.etch_factor,
            )
        if not is_embedded:
            return microstrip_z0_ohm(
                w,
                self.h_mm,
                self.t_mm,
                self.er,
                include_soldermask=self.include_soldermask,
                soldermask_er=self.soldermask_er,
                soldermask_c1_mm=self.soldermask_c1_mm,
                soldermask_c2_mm=self.soldermask_c2_mm,
                etch_factor=self.etch_factor,
            )
        assert self.b_mm is not None
        return stripline_z0_ohm(w, self.b_mm, self.t_mm, self.er, h1, etch_factor=self.etch_factor)

    def coupled(
        self,
        width_mm: float,
        gap_mm: float,
        *,
        coplanar_gap_mm: float | None = None,
    ) -> tuple[float, float, float, float]:
        w = max(width_mm, _MIN_WIDTH_MM)
        is_embedded = self.topology in {"stripline", "asymmetric_stripline"}
        h1 = self.h1_mm if self.topology == "asymmetric_stripline" else None
        if coplanar_gap_mm is not None:
            return cpwg_diff_impedance(
                w,
                max(gap_mm, 0.0),
                coplanar_gap_mm,
                self.h_mm,
                self.t_mm,
                self.er,
                embedded=is_embedded,
                b_mm=self.b_mm,
                h1_mm=h1,
                include_soldermask=self.include_soldermask and not is_embedded,
                soldermask_er=self.soldermask_er,
                c1_mm=self.soldermask_c1_mm,
                c2_mm=self.soldermask_c2_mm,
                c3_mm=self.soldermask_c3_mm,
                etch_factor=self.etch_factor,
            )
        return edge_coupled_diff_impedance(
            w,
            max(gap_mm, 0.0),
            self.h_mm,
            self.t_mm,
            self.er,
            topology=self.topology,
            b_mm=self.b_mm,
            h1_mm=h1,
            include_soldermask=self.include_soldermask and not is_embedded,
            soldermask_er=self.soldermask_er,
            c1_mm=self.soldermask_c1_mm,
            c2_mm=self.soldermask_c2_mm,
            c3_mm=self.soldermask_c3_mm,
            etch_factor=self.etch_factor,
        )


def _synthetic_gap_mm(copper: Sequence[StackupLayer], upper_idx: int) -> float:
    """Standard FR4 dielectric spacing between copper ``upper_idx`` and ``upper_idx + 1``."""
    n_cu = len(copper)
    total_cu = sum(max(layer.thickness_m, 0.0) * 1.0e3 for layer in copper)
    if n_cu <= 2:
        return max(_MIN_DIELECTRIC_MM, DEFAULT_BOARD_THICKNESS_MM - total_cu)
    is_outer_gap = upper_idx == 0 or upper_idx + 1 == n_cu - 1
    if is_outer_gap:
        return DEFAULT_OUTER_PREPREG_MM
    core_total = DEFAULT_BOARD_THICKNESS_MM - total_cu - 2.0 * DEFAULT_OUTER_PREPREG_MM
    return max(_MIN_DIELECTRIC_MM * 2.0, core_total / max(n_cu - 3, 1))


def _dielectric_between(
    ordered: Sequence[StackupLayer],
    pos_a: int,
    pos_b: int,
) -> tuple[float, float, float]:
    """Return ``(thickness_mm, eps_weighted_sum, eps_weight)`` between two stackup positions."""
    lo, hi = sorted((pos_a, pos_b))
    thickness = 0.0
    eps_sum = 0.0
    eps_w = 0.0
    for layer in ordered[lo + 1 : hi]:
        if layer.kind != "dielectric":
            continue
        th = max(layer.thickness_m, 0.0) * 1.0e3
        thickness += th
        if layer.permittivity is not None and layer.permittivity > 0.0 and th > 0.0:
            eps_sum += layer.permittivity * th
            eps_w += th
    return thickness, eps_sum, eps_w


def resolve_layer_transmission_geometry(
    board: BoardGeometry,
    layer_name: str,
    default_er: float = 4.2,
) -> LayerTransmissionGeometry:
    """Infer microstrip / stripline cross-section for ``layer_name`` from the stackup."""
    ordered = board.ordered_stackup()
    copper = [layer for layer in ordered if layer.kind == "copper"]
    cu_names = [layer.name for layer in copper]

    if layer_name not in cu_names:
        t_mm = DEFAULT_COPPER_THICKNESS_MM
        return LayerTransmissionGeometry(
            layer=layer_name,
            topology="microstrip",
            t_mm=t_mm,
            h_mm=DEFAULT_OUTER_PREPREG_MM,
            er=default_er,
            inferred=True,
            note="叠层中没有该层，按外层 1 oz FR4 微带线估算",
        )

    cu_idx = cu_names.index(layer_name)
    layer = copper[cu_idx]
    t_mm = layer.thickness_m * 1.0e3 if layer.thickness_m > 0.0 else DEFAULT_COPPER_THICKNESS_MM
    stack_pos = {id(item): pos for pos, item in enumerate(ordered)}
    my_pos = stack_pos[id(layer)]

    inferred = False
    gaps: list[tuple[str, float]] = []  # (reference layer, dielectric mm)
    eps_sum = 0.0
    eps_w = 0.0
    for nb_idx, upper_idx in ((cu_idx - 1, cu_idx - 1), (cu_idx + 1, cu_idx)):
        if not 0 <= nb_idx < len(copper):
            continue
        nb = copper[nb_idx]
        thickness, e_sum, e_w = _dielectric_between(ordered, my_pos, stack_pos[id(nb)])
        if thickness <= 1.0e-6:
            thickness = _synthetic_gap_mm(copper, upper_idx)
            inferred = True
        gaps.append((nb.name, thickness))
        eps_sum += e_sum
        eps_w += e_w

    er = eps_sum / eps_w if eps_w > 0.0 else float(default_er)
    note = "叠层缺少介质厚度，按常规 FR4 板厚估算" if inferred else ""

    if not gaps:
        h_mm = max(_MIN_DIELECTRIC_MM, DEFAULT_BOARD_THICKNESS_MM - t_mm)
        return LayerTransmissionGeometry(
            layer=layer_name,
            topology="microstrip",
            t_mm=t_mm,
            h_mm=h_mm,
            er=er,
            inferred=True,
            note="single copper layer; assumed reference across full board thickness",
        )

    if len(gaps) == 1:
        ref, h_mm = gaps[0]
        return LayerTransmissionGeometry(
            layer=layer_name,
            topology="microstrip",
            t_mm=t_mm,
            h_mm=h_mm,
            er=er,
            reference_layers=(ref,),
            inferred=inferred,
            note=note,
        )

    (ref_near, h1), (ref_far, h2) = gaps
    if h2 < h1:
        (ref_near, h1), (ref_far, h2) = (ref_far, h2), (ref_near, h1)
    b_mm = h1 + h2 + t_mm
    symmetric = (h2 - h1) <= _SYMMETRY_REL_TOL * h2
    return LayerTransmissionGeometry(
        layer=layer_name,
        topology="stripline" if symmetric else "asymmetric_stripline",
        t_mm=t_mm,
        h_mm=h1 if not symmetric else 0.5 * (h1 + h2),
        er=er,
        b_mm=b_mm,
        h1_mm=h1,
        h2_mm=h2,
        reference_layers=(ref_near, ref_far),
        inferred=inferred,
        note=note,
    )


# ---------------------------------------------------------------------------
# Differential pair detection & targets
# ---------------------------------------------------------------------------
def _is_reference_like(net: str) -> bool:
    return is_unassigned_net_name(net) or is_ground_like_net(net) or is_power_or_supply_net(net)


def detect_differential_pairs(
    net_names: Sequence[str], *, explicit: bool = False
) -> list[tuple[str, str, str]]:
    """Pair complementary nets into sorted ``(pair_name, pos_net, neg_net)`` tuples.

    Supports ``_P/_N``, ``+/-``, ``DP/DM``, ``D+/D-``, ``TXP/TXN``, ``RXP/RXN``,
    ``_DP/_DN`` and ``CLKP/CLKN`` (case-insensitive). Each net is used at most once;
    power and ground nets are ignored.
    """
    names = sorted(
        {
            n
            for n in net_names
            if not _is_reference_like(n)
            and (explicit or not is_non_high_speed_net(n, has_complementary_mate=True))
        }
    )
    used: set[str] = set()
    pairs: list[tuple[str, str, str]] = []
    diff_families = _effective_diff_families()

    for family, pattern, pos_tok, neg_tok in diff_families:
        groups: dict[tuple[str, str], dict[str, list[tuple[str, str]]]] = {}
        for net in names:
            if net in used:
                continue
            m = pattern.match(net)
            if m is None:
                continue
            pol = m.group("pol").upper()
            if pol not in (pos_tok, neg_tok):
                continue
            key = (m.group("pre").upper(), m.group("suf"))
            side = "pos" if pol == pos_tok else "neg"
            pretty = (m.group("pre") + m.group("suf")) if family == "pm_sign" else ""
            if not pretty:
                base = m.group("pre")
                if family == "dp_dm" or (family == "p_n" and base.upper().endswith("_D")):
                    base = base[:-1]
                pretty = base.rstrip("_-. ") + m.group("suf")
            groups.setdefault(key, {"pos": [], "neg": []})[side].append((net, pretty))

        for key in sorted(groups):
            sides = groups[key]
            pos_list = [item for item in sorted(sides["pos"]) if item[0] not in used]
            neg_list = [item for item in sorted(sides["neg"]) if item[0] not in used]
            if not pos_list or not neg_list:
                continue
            pos_net, pretty = pos_list[0]
            neg_net = neg_list[0][0]
            pair_name = pretty.rstrip("_-. ") or f"{pos_net}/{neg_net}"
            used.update((pos_net, neg_net))
            pairs.append((pair_name, pos_net, neg_net))

    # Second pass: pin-mux compound net names whose MCU pin prefix differs
    # (e.g. ``PB11/UD+`` paired with ``PB10/UD-``).
    compound_remaining = [
        n for n in names if n not in used and len(split_compound_net_segments(n)) > 1
    ]
    if len(compound_remaining) >= 2:
        for family, pattern, pos_tok, neg_tok in diff_families:
            seg_groups: dict[tuple[str, str], dict[str, list[tuple[str, str]]]] = {}
            for net in compound_remaining:
                if net in used:
                    continue
                for seg in split_compound_net_segments(net):
                    if is_gpio_pin_segment(seg):
                        continue
                    m = pattern.match(seg)
                    if m is None:
                        continue
                    pol = m.group("pol").upper()
                    if pol not in (pos_tok, neg_tok):
                        continue
                    pre_txt = m.group("pre")
                    if is_gpio_pin_segment(pre_txt):
                        continue
                    key = (pre_txt.upper(), m.group("suf"))
                    side = "pos" if pol == pos_tok else "neg"
                    pretty = (pre_txt + m.group("suf")) if family == "pm_sign" else ""
                    if not pretty:
                        base = pre_txt
                        if family == "dp_dm" or (family == "p_n" and base.upper().endswith("_D")):
                            base = base[:-1]
                        pretty = base.rstrip("_-. ") + m.group("suf")
                    seg_groups.setdefault(key, {"pos": [], "neg": []})[side].append((net, pretty))
                    break

            for key in sorted(seg_groups):
                sides = seg_groups[key]
                pos_list = [item for item in sorted(sides["pos"]) if item[0] not in used]
                neg_list = [item for item in sorted(sides["neg"]) if item[0] not in used]
                if not pos_list or not neg_list:
                    continue
                pos_net, pretty = pos_list[0]
                neg_net = neg_list[0][0]
                if pos_net == neg_net:
                    continue
                pair_name = pretty.rstrip("_-. ") or f"{pos_net}/{neg_net}"
                used.update((pos_net, neg_net))
                pairs.append((pair_name, pos_net, neg_net))

    pairs.sort(key=lambda item: (item[0].upper(), item[1], item[2]))
    return pairs


def _component_model_descriptor(comp: Any) -> str:
    return " ".join(
        str(getattr(comp, attr, "") or "")
        for attr in ("value", "footprint", "footprint_name", "part_class")
    )


def _usb_ref_hint(refdes: str, pads: Iterable[Any]) -> bool:
    """A USB designator is weak evidence when the model lacks a protocol."""
    return bool(re.fullmatch(r"USB\d+", refdes, re.I)) and not any(
        _HUNDRED_OHM_TOKEN_RE.search(p.net or "") for p in pads
    )


def _shared_components_for_pair(
    board: BoardGeometry, pos_net: str, neg_net: str
) -> list[Any]:
    pos_refs = {p.refdes for p in board.pads if p.net == pos_net and p.refdes}
    neg_refs = {p.refdes for p in board.pads if p.net == neg_net and p.refdes}
    shared = pos_refs & neg_refs
    if not shared:
        return []
    return [c for c in board.components if c.refdes in shared]


def _pair_is_geometrically_coupled(
    segs_a: Sequence[TraceSegment],
    segs_b: Sequence[TraceSegment],
    *,
    min_length_mm: float = 2.0,
    min_ratio: float = 0.60,
    min_len_symmetry: float = 0.65,
) -> bool:
    """Return True when two routed nets run closely in parallel on a shared layer."""
    if not segs_a or not segs_b:
        return False
    len_a = sum(_seg_length(s) for s in segs_a)
    len_b = sum(_seg_length(s) for s in segs_b)
    short_len = min(len_a, len_b)
    long_len = max(len_a, len_b)
    if short_len < min_length_mm or long_len <= 1e-6 or (short_len / long_len) < min_len_symmetry:
        return False

    short_segs, other_segs = (segs_a, segs_b) if len_a <= len_b else (segs_b, segs_a)
    other_by_layer: dict[str, tuple[STRtree, list[float]]] = {}
    by_ly_lines: dict[str, list[LineString]] = {}
    by_ly_widths: dict[str, list[float]] = {}
    for seg in other_segs:
        if _seg_length(seg) <= 1e-6:
            continue
        by_ly_lines.setdefault(seg.layer, []).append(LineString([seg.start_mm, seg.end_mm]))
        by_ly_widths.setdefault(seg.layer, []).append(seg.width_mm)
    for ly, lines in by_ly_lines.items():
        other_by_layer[ly] = (STRtree(lines), by_ly_widths[ly])

    total_w = 0.0
    coupled_w = 0.0
    for seg in short_segs:
        length = _seg_length(seg)
        if length <= 1e-6:
            continue
        samples = _sample_segment(seg, length)
        partner = other_by_layer.get(seg.layer)
        max_gap = max(3.5 * seg.width_mm, 0.8)
        window = max_gap + seg.width_mm + 0.5
        nearest_idx: dict[int, tuple[int, float]] = {}
        if partner is not None:
            pts = [Point(x, y) for x, y, _ in samples]
            idx_arr, dist_arr = partner[0].query_nearest(
                pts, max_distance=window, return_distance=True, all_matches=False
            )
            for q_idx, g_idx, d_val in zip(idx_arr[0], idx_arr[1], dist_arr, strict=True):
                qi = int(q_idx)
                dv = float(d_val)
                prev = nearest_idx.get(qi)
                if prev is None or dv < prev[1]:
                    nearest_idx[qi] = (int(g_idx), dv)
        for qi, (_, _, weight) in enumerate(samples):
            total_w += weight
            hit = nearest_idx.get(qi)
            if hit is not None and partner is not None:
                pw = partner[1][hit[0]]
                gap = hit[1] - 0.5 * (seg.width_mm + pw)
                if 0.03 <= gap <= max_gap:
                    coupled_w += weight
    return total_w > 0.0 and (coupled_w / total_w) >= min_ratio


def detect_topology_diff_pairs(
    board: BoardGeometry,
    traces_by_net: dict[str, list[TraceSegment]],
    already_paired: set[str],
) -> list[tuple[str, str, str]]:
    """Discover differential pairs without relying on net-name regexes.

    1. USB Type-C connector pin topology: A6/B6 (D+) paired with A7/B7 (D-).
    2. Shared USB/high-speed interface component + tightly coupled parallel routing.
    """
    used = set(already_paired)
    discovered: list[tuple[str, str, str]] = []
    comp_by_ref = {c.refdes: c for c in board.components if c.refdes}
    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    eligible = {net for net in traces_by_net if not is_non_high_speed_net(net)}

    # 1. USB Type-C pinout direct detection (A6/B6 = D+, A7/B7 = D-)
    for refdes in sorted(pads_by_ref):
        comp = comp_by_ref.get(refdes)
        if comp is None or not _matches_typec_component(_component_model_descriptor(comp)):
            continue
        dp_nets = sorted(
            {
                p.net
                for p in pads_by_ref[refdes]
                if p.net
                and p.net not in used
                and p.net in eligible
                and str(p.pin or "").strip().upper() in {"A6", "B6"}
            }
        )
        dm_nets = sorted(
            {
                p.net
                for p in pads_by_ref[refdes]
                if p.net
                and p.net not in used
                and p.net in eligible
                and str(p.pin or "").strip().upper() in {"A7", "B7"}
            }
        )
        if dp_nets and dm_nets and dp_nets[0] != dm_nets[0]:
            pos_net, neg_net = dp_nets[0], dm_nets[0]
            used.update((pos_net, neg_net))
            discovered.append((f"{refdes}_USB", pos_net, neg_net))

    # 2. Shared USB / high-speed component + tightly coupled parallel routing
    for refdes in sorted(pads_by_ref):
        comp = comp_by_ref.get(refdes)
        if comp is None:
            continue
        desc = _component_model_descriptor(comp)
        hundred = _matches_hundred_ohm_component(desc)
        usb_ref = _usb_ref_hint(refdes, pads_by_ref[refdes])
        is_usb_comp = not hundred and (_matches_usb_component(desc) or usb_ref)
        is_hs_comp = is_usb_comp or hundred
        if not is_hs_comp:
            continue
        sig_nets = sorted(
            {
                p.net
                for p in pads_by_ref[refdes]
                if p.net
                and p.net not in used
                and p.net in eligible
                and not _TYPEC_AUX_NET_RE.search(p.net)
            }
        )
        for i in range(len(sig_nets)):
            na = sig_nets[i]
            if na in used:
                continue
            for j in range(i + 1, len(sig_nets)):
                nb = sig_nets[j]
                if nb in used:
                    continue
                if _pair_is_geometrically_coupled(traces_by_net[na], traces_by_net[nb]):
                    used.update((na, nb))
                    prefix = f"{refdes}_USB" if is_usb_comp else f"{refdes}_DIFF"
                    discovered.append((f"{prefix}({na}/{nb})", na, nb))
                    break

    return discovered


def infer_target_diff_impedance_ohm(
    pair_name: str,
    pos_net: str = "",
    neg_net: str = "",
    *,
    board: BoardGeometry | None = None,
    default_ohm: float = 100.0,
) -> float:
    """90 ohm for USB data pairs, 100 ohm for ETH/HDMI/PCIe/MIPI/LVDS/DDR/SerDes & default.

    Combines hardware topology (connected USB / high-speed components when ``board`` is
    provided) with net-name conventions (including ``D+/D-``, ``DP/DM``, ``DP/DN``,
    ``D_P/D_N``, ``D_PLUS/D_MINUS``, ``UD+/UD-`` variants).
    """
    name = pair_name.strip()
    pos = pos_net.strip()
    neg = neg_net.strip()
    # Actual routed names take precedence over synthetic component labels.
    for label in (f"{pos} {neg}".strip(), re.sub(r"^USB\d+_DIFF", "", name, flags=re.I)):
        if _HUNDRED_OHM_TOKEN_RE.search(label):
            return 100.0
        if _USB_TOKEN_RE.search(label):
            return 90.0

    # 2. Hardware topology: shared USB / high-speed connector or transceiver.
    if board is not None and pos and neg:
        shared = _shared_components_for_pair(board, pos, neg)
        if shared:
            descs = [_component_model_descriptor(c) for c in shared]
            if any(_matches_hundred_ohm_component(d) for d in descs):
                return 100.0
            usb_model = any(_matches_usb_component(d) for d in descs)
            usb_hint = any(
                _usb_ref_hint(c.refdes, (p for p in board.pads if p.refdes == c.refdes))
                for c in shared
            )
            if (usb_model or usb_hint) and not (
                _TYPEC_AUX_NET_RE.search(pos) or _TYPEC_AUX_NET_RE.search(neg)
            ):
                return 90.0

    # 3. Bare / prefixed USB 2.0 data-pair naming variants (D+/D-, DP/DM, DP/DN, D_P/D_N...).
    if _USB_DATA_PAIR_RE.search(name):
        return 90.0
    if pos and neg:
        if (_USB_DP_SUFFIX_RE.search(pos) and _USB_DM_SUFFIX_RE.search(neg)) or (
            _USB_DP_SUFFIX_RE.search(neg) and _USB_DM_SUFFIX_RE.search(pos)
        ):
            return 90.0
        if (_USB_DPLUS_SUFFIX_RE.search(pos) and _USB_DMINUS_SUFFIX_RE.search(neg)) or (
            _USB_DPLUS_SUFFIX_RE.search(neg) and _USB_DMINUS_SUFFIX_RE.search(pos)
        ):
            return 90.0
    elif pos:
        if _USB_DP_SUFFIX_RE.search(pos) or _USB_DPLUS_SUFFIX_RE.search(pos):
            return 90.0
    elif neg and (_USB_DM_SUFFIX_RE.search(neg) or _USB_DMINUS_SUFFIX_RE.search(neg)):
        return 90.0
    return float(default_ohm)


# ---------------------------------------------------------------------------
# Report dataclasses
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ImpedanceTraceCheck:
    net: str
    layer: str
    topology: str
    width_mm: float
    dielectric_h_mm: float
    copper_thickness_um: float
    er: float
    z0_ohm: float
    target_z0_ohm: float
    deviation_pct: float
    eps_eff: float
    length_mm: float
    delay_ps: float
    passed: bool
    max_step_ohm: float
    worst_point_mm: tuple[float, float]
    note: str = ""
    suggested_width_mm: float | None = None
    fix_suggestion: str = ""
    model: dict = field(default_factory=dict)
    fab_band: dict | None = None


@dataclass(slots=True)
class DiffPairCheck:
    pair_name: str
    pos_net: str
    neg_net: str
    layer: str
    topology: str
    width_mm: float
    gap_mm: float | None
    z_even_ohm: float
    z_odd_ohm: float
    z_diff_ohm: float
    target_z_diff_ohm: float
    deviation_pct: float
    pos_length_mm: float
    neg_length_mm: float
    length_skew_mm: float
    delay_skew_ps: float
    max_skew_ps: float
    coupled_ratio: float
    passed: bool
    worst_point_mm: tuple[float, float]
    note: str = ""
    suggested_width_mm: float | None = None
    fix_suggestion: str = ""
    model: dict = field(default_factory=dict)
    fab_band: dict | None = None
    section_stats: dict = field(default_factory=dict)


def _q_point(pt: tuple[float, float]) -> list[float | None]:
    return [quantize_float(pt[0], PREC_MM), quantize_float(pt[1], PREC_MM)]


def _se_check_dict(c: ImpedanceTraceCheck) -> dict[str, Any]:
    return {
        "net": c.net,
        "layer": c.layer,
        "topology": c.topology,
        "width_mm": quantize_float(c.width_mm, PREC_MM),
        "dielectric_h_mm": quantize_float(c.dielectric_h_mm, PREC_MM),
        "copper_thickness_um": quantize_float(c.copper_thickness_um, 2),
        "er": quantize_float(c.er, 3),
        "z0_ohm": quantize_float(c.z0_ohm, _PREC_OHM),
        "target_z0_ohm": quantize_float(c.target_z0_ohm, _PREC_OHM),
        "deviation_pct": quantize_float(c.deviation_pct, 3),
        "eps_eff": quantize_float(c.eps_eff, 4),
        "length_mm": quantize_float(c.length_mm, PREC_MM),
        "delay_ps": quantize_float(c.delay_ps, _PREC_PS),
        "passed": bool(c.passed),
        "max_step_ohm": quantize_float(c.max_step_ohm, _PREC_OHM),
        "worst_point_mm": _q_point(c.worst_point_mm),
        "note": c.note,
        "suggested_width_mm": quantize_float(c.suggested_width_mm, PREC_MM),
        "fix_suggestion": c.fix_suggestion,
        **c.model,
        "fab_band": c.fab_band,
    }


def _dp_check_dict(c: DiffPairCheck) -> dict[str, Any]:
    return {
        "pair_name": c.pair_name,
        "pos_net": c.pos_net,
        "neg_net": c.neg_net,
        "layer": c.layer,
        "topology": c.topology,
        "width_mm": quantize_float(c.width_mm, PREC_MM),
        "gap_mm": quantize_float(c.gap_mm, PREC_MM),
        "z_even_ohm": quantize_float(c.z_even_ohm, _PREC_OHM),
        "z_odd_ohm": quantize_float(c.z_odd_ohm, _PREC_OHM),
        "z_diff_ohm": quantize_float(c.z_diff_ohm, _PREC_OHM),
        "target_z_diff_ohm": quantize_float(c.target_z_diff_ohm, _PREC_OHM),
        "deviation_pct": quantize_float(c.deviation_pct, 3),
        "pos_length_mm": quantize_float(c.pos_length_mm, PREC_MM),
        "neg_length_mm": quantize_float(c.neg_length_mm, PREC_MM),
        "length_skew_mm": quantize_float(c.length_skew_mm, PREC_MM),
        "delay_skew_ps": quantize_float(c.delay_skew_ps, _PREC_PS),
        "max_skew_ps": quantize_float(c.max_skew_ps, _PREC_PS),
        "coupled_ratio": quantize_float(c.coupled_ratio, PREC_RATIO),
        "section_stats": c.section_stats,
        "passed": bool(c.passed),
        "worst_point_mm": _q_point(c.worst_point_mm),
        "note": c.note,
        "suggested_width_mm": quantize_float(c.suggested_width_mm, PREC_MM),
        "fix_suggestion": c.fix_suggestion,
        **c.model,
        "fab_band": c.fab_band,
    }


@dataclass(slots=True)
class BoardImpedanceReport:
    board_name: str
    scanned_nets: list[str]
    single_ended_checks: list[ImpedanceTraceCheck] = field(default_factory=list)
    diff_pair_checks: list[DiffPairCheck] = field(default_factory=list)
    violations_count: int = 0
    passed: bool = True
    stackup_inferred_er: float = 4.2
    note: str = ""
    stackup_preset: str | None = None
    include_soldermask: bool = True

    unresolved_sections: list[dict[str, Any]] = field(default_factory=list)

    def to_compact_dict(self, *, top_n: int = 10) -> dict[str, Any]:
        """Canonical, quantized, worst-first Top-N payload (byte-stable across runs)."""
        se_kept, se_omitted = truncate_top_n(self.single_ended_checks, top_n)
        dp_kept, dp_omitted = truncate_top_n(self.diff_pair_checks, top_n)
        payload: dict[str, Any] = {
            "board": self.board_name,
            "passed": bool(self.passed),
            "violations_count": int(self.violations_count),
            "scanned_nets_count": len(self.scanned_nets),
            "stackup_inferred_er": quantize_float(self.stackup_inferred_er, 3),
            "stackup_preset": self.stackup_preset,
            "single_ended": [_se_check_dict(c) for c in se_kept],
            "diff_pairs": [_dp_check_dict(c) for c in dp_kept],
            "single_ended_omitted": se_omitted,
            "diff_pairs_omitted": dp_omitted,
            "note": self.note,
        }
        if self.unresolved_sections:
            payload["unresolved_sections"] = list(self.unresolved_sections)
        compacted = compact_value(
            payload,
            omit_defaults={"single_ended_omitted": 0, "diff_pairs_omitted": 0},
            keep_keys=frozenset(
                {"passed", "violations_count", "single_ended", "diff_pairs"}
            ),
        )
        assert isinstance(compacted, dict)
        return compacted


# ---------------------------------------------------------------------------
# Board scanner
# ---------------------------------------------------------------------------
def _seg_length(seg: TraceSegment) -> float:
    return seg.path_length_mm


def _midpoint(seg: TraceSegment) -> tuple[float, float]:
    return (
        0.5 * (seg.start_mm[0] + seg.end_mm[0]),
        0.5 * (seg.start_mm[1] + seg.end_mm[1]),
    )


def _endpoint_key(pt: tuple[float, float]) -> tuple[float, float]:
    return (round(pt[0], _ENDPOINT_DECIMALS) + 0.0, round(pt[1], _ENDPOINT_DECIMALS) + 0.0)


def _stackup_mean_er(board: BoardGeometry, default_er: float) -> float:
    num = 0.0
    den = 0.0
    for layer in board.ordered_stackup():
        if layer.kind != "dielectric" or layer.permittivity is None:
            continue
        th = max(layer.thickness_m, 0.0)
        if th <= 0.0 or layer.permittivity <= 0.0:
            continue
        num += layer.permittivity * th
        den += th
    return num / den if den > 0.0 else float(default_er)


@lru_cache(maxsize=4096)
def _scan_field_section(xs, backend, resolution):
    """Read-only scalar/matrix results keyed by the entire frozen cross section."""
    from .xs_field_2d import NoReferenceGround, solve_cross_section

    try:
        return solve_cross_section(xs, backend=backend, resolution=resolution, cache_size=0)
    except NoReferenceGround as exc:
        # A missing reference is local evidence, not a numerical impedance.
        return {
            "available": False,
            "reason": str(exc),
            "warnings": (
                ["overlapping_coplanar_pour_omitted"] if xs.ignored_overlapping_pour else []
            ),
        }


class _ScanContext:
    """Per-scan caches for layer geometry, CPWG ground-pour index, and impedance."""

    def __init__(
        self,
        board: BoardGeometry,
        default_er: float,
        *,
        include_soldermask: bool = True,
        soldermask_er: float = DEFAULT_SOLDERMASK_ER,
        soldermask_c1_mm: float = DEFAULT_SOLDERMASK_C1_MM,
        soldermask_c2_mm: float = DEFAULT_SOLDERMASK_C2_MM,
        soldermask_c3_mm: float = DEFAULT_SOLDERMASK_C3_MM,
        etch_factor: float | None = DEFAULT_ETCH_FACTOR,
        detect_cpwg: bool = True,
    ) -> None:
        self.board = board
        self.default_er = default_er
        self.include_soldermask = include_soldermask
        self.soldermask_er = soldermask_er
        self.soldermask_c1_mm = soldermask_c1_mm
        self.soldermask_c2_mm = soldermask_c2_mm
        self.soldermask_c3_mm = soldermask_c3_mm
        self.etch_factor = etch_factor
        self.detect_cpwg = detect_cpwg
        self.solver = "formula"
        self.field_backend = "auto"
        self.field_resolution = 6
        self.sections = {}
        self.ignored_pours: set[str] = set()
        self.unresolved = {}
        self.levels = {}
        self._geom: dict[str, LayerTransmissionGeometry] = {}
        self._z0: dict[tuple[str, float, float | None], tuple[float, float]] = {}
        self._gnd_trees: dict[str, STRtree] = {}
        self._ref_copper_index: Any = None
        self._ref_cuts: Any = None
        self._split_segs_cache: dict[int, tuple[TraceSegment, ...]] = {}
        self._seg_sections: dict[tuple[int, float | None, float | None], Any] = {}
        if detect_cpwg:
            self._build_gnd_trees()

    def split_segment_for_reference(self, seg: TraceSegment) -> tuple[TraceSegment, ...]:
        """Split a straight/arc segment across reference plane cuts when solving 2D sections."""
        if self.solver == "formula" or not self.board.polygons:
            return (seg,)
        cached = self._split_segs_cache.get(id(seg))
        if cached is not None:
            return cached
        from .xs_field_2d import ReferenceCopperIndex

        if self._ref_copper_index is None:
            self._ref_copper_index = ReferenceCopperIndex(self.board)
        if not self._ref_copper_index.has_any():
            self._split_segs_cache[id(seg)] = (seg,)
            return (seg,)
        geom = self.geometry(seg.layer)
        if not geom.reference_layers:
            self._split_segs_cache[id(seg)] = (seg,)
            return (seg,)
        line = LineString([seg.start_mm, seg.end_mm])
        chord = float(line.length)
        if chord <= 1.0e-6:
            self._split_segs_cache[id(seg)] = (seg,)
            return (seg,)
        # Fast path: if every reference layer has a single net pour covering the segment, no split.
        all_covered = True
        for ref_ly in geom.reference_layers:
            if not self._ref_copper_index.covering_by_net(ref_ly, line):
                all_covered = False
                break
        if all_covered:
            self._split_segs_cache[id(seg)] = (seg,)
            return (seg,)
        if self._ref_cuts is None:
            from .si_pair import ReferenceCuts

            self._ref_cuts = ReferenceCuts(self.board)
        from shapely import get_coordinates
        from shapely.geometry import Point

        cuts = {0.0, chord}
        for ref_ly in geom.reference_layers:
            for plane in self._ref_cuts.planes.get(ref_ly, ()):
                boundary = self._ref_cuts.boundaries.get(id(plane))
                if boundary is None or not boundary.intersects(line):
                    continue
                parts = line.intersection(boundary)
                for pt in get_coordinates(parts):
                    cuts.add(float(line.project(Point(pt))))
        positions = sorted(cuts)
        if len(positions) <= 2:
            self._split_segs_cache[id(seg)] = (seg,)
            return (seg,)
        total_phys = _seg_length(seg)
        scale = total_phys / chord if seg.arc_length_mm is not None else None
        out: list[TraceSegment] = []
        for lo, hi in zip(positions, positions[1:], strict=False):
            if hi - lo <= 1.0e-5:
                continue
            p0 = tuple(float(v) for v in line.interpolate(lo).coords[0])
            p1 = tuple(float(v) for v in line.interpolate(hi).coords[0])
            sub_arc = (hi - lo) * scale if scale is not None else None
            out.append(
                TraceSegment(
                    net=seg.net,
                    layer=seg.layer,
                    start_mm=p0,
                    end_mm=p1,
                    width_mm=seg.width_mm,
                    is_arc=seg.is_arc,
                    arc_length_mm=sub_arc,
                )
            )
        res = tuple(out) if len(out) > 1 else (seg,)
        self._split_segs_cache[id(seg)] = res
        return res

    def _extract_field_section(self, seg, gap=None, partner=None):
        from .xs_field_2d import ReferenceCopperIndex, extract_cross_section

        if self.solver == "formula":
            return None
        if self._ref_copper_index is None:
            self._ref_copper_index = ReferenceCopperIndex(self.board)
        geom = self.geometry(seg.layer)
        seg_key = (id(seg), gap, partner)
        xs = self._seg_sections.get(seg_key)
        if xs is None:
            xs = extract_cross_section(
                self.board,
                seg,
                geom,
                gap,
                partner,
                copper_index=self._ref_copper_index,
                interval_digits=3,
            )
            self._seg_sections[seg_key] = xs
        if xs.ignored_overlapping_pour:
            self.ignored_pours.add(seg.net)
        if self.solver == "auto" and not (
            xs.slots_mm
            or xs.coplanar_mm
            or xs.upper_slots_mm
            or gap is not None
            or geom.topology == "asymmetric_stripline"
            or xs.absent_lower_reference
            or (len(geom.reference_layers) > 1 and xs.absent_upper_reference)
        ):
            return None
        return xs

    def prefetch_field_sections(self, sections: Iterable[Any]) -> None:
        if self.solver == "formula":
            return
        pending = [
            xs for xs in dict.fromkeys(sections) if xs is not None and xs not in self.sections
        ]
        if not pending:
            return
        if len(pending) == 1:
            xs = pending[0]
            self.sections[xs] = _scan_field_section(
                xs, self.field_backend, self.field_resolution
            )
            return
        budget = current_performance_budget()
        if budget is not None:
            max_workers = min(len(pending), max(1, budget.cpu_threads))
        else:
            max_workers = min(len(pending), os.cpu_count() or 4, 12)
        from .parallel_pool import sweep_threads

        with sweep_threads.limit(), ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(
                pool.map(
                    lambda xs: _scan_field_section(xs, self.field_backend, self.field_resolution),
                    pending,
                )
            )
        for xs, res in zip(pending, results, strict=True):
            self.sections[xs] = res

    def field_section(self, seg, gap=None, partner=None):
        if self.solver == "formula":
            return None
        xs = self._extract_field_section(seg, gap, partner)
        if xs is None:
            return None
        if xs not in self.sections:
            self.sections[xs] = _scan_field_section(
                xs, self.field_backend, self.field_resolution
            )
        result = self.sections[xs]
        if result.get("available") is False:
            from .xs_field_2d import NoReferenceGround

            self.unresolved[seg.net, seg.layer] = dict(net=seg.net, layer=seg.layer, **result)
            raise NoReferenceGround(result["reason"])
        self.levels[seg.net, gap is not None] = result["accuracy"]["level"]
        return result

    def _build_gnd_trees(self) -> None:
        by_layer: dict[str, list[Polygon]] = {}
        for poly in self.board.polygons:
            if not poly.net or not is_ground_like_net(poly.net):
                continue
            if len(poly.exterior_mm) < 3:
                continue
            shp = Polygon(poly.exterior_mm, holes=poly.holes_mm or None)
            if not shp.is_valid:
                shp = shp.buffer(0)
            if shp.is_empty:
                continue
            if shp.geom_type == "Polygon":
                by_layer.setdefault(poly.layer, []).append(shp)
            elif shp.geom_type == "MultiPolygon":
                by_layer.setdefault(poly.layer, []).extend(list(shp.geoms))
        for layer, polys in by_layer.items():
            if polys:
                self._gnd_trees[layer] = STRtree(polys)

    def coplanar_gap_mm(self, seg: TraceSegment) -> float | None:
        """Edge-to-edge gap (mm) to same-layer GND pour if within ``3h``, else ``None``."""
        if not self.detect_cpwg:
            return None
        entry = self._gnd_trees.get(seg.layer)
        if entry is None:
            return None
        geom = self.geometry(seg.layer)
        max_center_dist = _CPWG_DETECTION_RATIO * geom.h_mm + 0.5 * seg.width_mm
        line = LineString([seg.start_mm, seg.end_mm])
        # GEOS already computes this exact distance during the tree search.
        _, distances = entry.query_nearest(
            line, max_distance=max_center_dist, return_distance=True, all_matches=False
        )
        if not len(distances):
            return None
        dist = float(distances[0])
        if dist <= 1.0e-6 or dist > max_center_dist:
            return None
        gap = dist - 0.5 * seg.width_mm
        if gap <= 1.0e-4 or gap > _CPWG_DETECTION_RATIO * geom.h_mm:
            return None
        return gap

    def geometry(self, layer: str) -> LayerTransmissionGeometry:
        geom = self._geom.get(layer)
        if geom is None:
            base = _resolve_layer_transmission_geometry(self.board, layer, self.default_er)
            geom = LayerTransmissionGeometry(
                layer=base.layer,
                topology=base.topology,
                t_mm=base.t_mm,
                h_mm=base.h_mm,
                er=base.er,
                b_mm=base.b_mm,
                h1_mm=base.h1_mm,
                h2_mm=base.h2_mm,
                reference_layers=base.reference_layers,
                inferred=base.inferred,
                note=base.note,
                include_soldermask=self.include_soldermask,
                soldermask_er=self.soldermask_er,
                soldermask_c1_mm=self.soldermask_c1_mm,
                soldermask_c2_mm=self.soldermask_c2_mm,
                soldermask_c3_mm=self.soldermask_c3_mm,
                etch_factor=self.etch_factor if self.include_soldermask else None,
            )
            self._geom[layer] = geom
        return geom

    def z0(
        self,
        layer: str,
        width_mm: float,
        *,
        coplanar_gap_mm: float | None = None,
    ) -> tuple[float, float]:
        q_gap = round(coplanar_gap_mm, 4) if coplanar_gap_mm is not None else None
        key = (layer, round(width_mm, 6), q_gap)
        val = self._z0.get(key)
        if val is None:
            val = self.geometry(layer).z0(width_mm, coplanar_gap_mm=q_gap)
            self._z0[key] = val
        return val


@dataclass(slots=True)
class _NetStats:
    net: str
    segments: list[TraceSegment]
    lengths: list[float]
    z0s: list[float]
    eps: list[float]
    total_length_mm: float
    delay_ps: float
    dominant_layer: str
    layer_lengths: dict[str, float]
    cpwg_length_mm: float = 0.0


def _net_stats(ctx: _ScanContext, net: str, segs: Sequence[TraceSegment]) -> _NetStats | None:
    kept: list[TraceSegment] = []
    lengths: list[float] = []
    z0s: list[float] = []
    eps: list[float] = []
    layer_len: dict[str, float] = {}
    delay = 0.0
    cpwg_len = 0.0
    for raw_seg in segs:
        if _seg_length(raw_seg) <= 1.0e-9 or raw_seg.width_mm <= 0.0:
            continue
        for seg in ctx.split_segment_for_reference(raw_seg):
            length = _seg_length(seg)
            if length <= 1.0e-9 or seg.width_mm <= 0.0:
                continue
            gap = ctx.coplanar_gap_mm(seg)
            if gap is not None:
                cpwg_len += length
            z0, eps_eff = ctx.z0(seg.layer, seg.width_mm, coplanar_gap_mm=gap)
            if result := ctx.field_section(seg):
                z0, eps_eff = result["z0_ohm"], result["eps_eff"]
            kept.append(seg)
            lengths.append(length)
            z0s.append(z0)
            eps.append(eps_eff)
            layer_len[seg.layer] = layer_len.get(seg.layer, 0.0) + length
            delay += propagation_delay_ps(length, eps_eff)
    if not kept:
        return None
    dominant = sorted(layer_len.items(), key=lambda kv: (-round(kv[1], 6), kv[0]))[0][0]
    return _NetStats(
        net=net,
        segments=kept,
        lengths=lengths,
        z0s=z0s,
        eps=eps,
        total_length_mm=sum(lengths),
        delay_ps=delay,
        dominant_layer=dominant,
        layer_lengths=layer_len,
        cpwg_length_mm=cpwg_len,
    )


def _impedance_steps(stats: _NetStats) -> tuple[float, tuple[float, float] | None]:
    """Largest impedance discontinuity at shared segment endpoints (incl. via transitions)."""
    by_point: dict[tuple[float, float], list[float]] = {}
    for seg, z0 in zip(stats.segments, stats.z0s, strict=True):
        for pt in (seg.start_mm, seg.end_mm):
            by_point.setdefault(_endpoint_key(pt), []).append(z0)

    best = 0.0
    best_pt: tuple[float, float] | None = None
    shared = False
    for pt in sorted(by_point):
        zs = by_point[pt]
        if len(zs) < 2:
            continue
        shared = True
        step = max(zs) - min(zs)
        if step > best + 1.0e-9:
            best = step
            best_pt = pt

    if not shared and len(stats.segments) > 1:
        # Disjoint segment soup (no shared endpoints): fall back to global spread.
        spread = max(stats.z0s) - min(stats.z0s)
        if spread > 1.0e-9:
            idx = int(np.argmax(np.abs(np.asarray(stats.z0s) - np.mean(stats.z0s))))
            return spread, _midpoint(stats.segments[idx])
    return best, best_pt


def _build_se_check(
    ctx: _ScanContext,
    stats: _NetStats,
    *,
    target: float,
    tolerance_pct: float,
    diff_member: bool,
    incomplete_diff_member: bool = False,
) -> tuple[ImpedanceTraceCheck, float]:
    lengths = np.asarray(stats.lengths)
    z0s = np.asarray(stats.z0s)
    total = float(lengths.sum())
    z_mean = float((z0s * lengths).sum() / total)
    eps_mean = float((np.asarray(stats.eps) * lengths).sum() / total)

    dom = stats.dominant_layer
    dom_w = [s.width_mm * ln for s, ln in zip(stats.segments, stats.lengths, strict=True)
             if s.layer == dom]
    width = sum(dom_w) / stats.layer_lengths[dom]
    geom = ctx.geometry(dom)

    deviation = (z_mean - target) / target * 100.0
    step, step_pt = _impedance_steps(stats)
    step_limit = target * tolerance_pct / 100.0
    step_bad = step > step_limit
    dev_bad = abs(deviation) > tolerance_pct

    if step_pt is not None and step_bad:
        worst_pt = step_pt
    else:
        idx = int(np.argmax(np.abs(z0s - target)))
        worst_pt = _midpoint(stats.segments[idx])

    notes: list[str] = []
    if diff_member:
        passed = not step_bad
        notes.append("差分线成员，阻抗按差分对判定")
    elif incomplete_diff_member:
        passed = not step_bad
        notes.append("差分对不完整（另一根尚未布线）")
    else:
        passed = not (dev_bad or step_bad)
        if dev_bad:
            notes.append(
                f"阻抗 {z_mean:.1f} Ω，比目标 {target:.0f} Ω 偏{'高' if deviation > 0 else '低'} "
                f"{abs(deviation):.1f}%"
            )
    if step_bad:
        notes.append(f"线上阻抗突变 {step:.1f} Ω（线宽或换层变化处）")
    if geom.note:
        notes.append(geom.note)

    severity = max(
        0.0
        if (diff_member or incomplete_diff_member)
        else abs(deviation) / max(tolerance_pct, 1.0e-9),
        step / max(step_limit, 1.0e-9),
    )
    suggested_w: float | None = None
    fixes: list[str] = []
    if dev_bad and not (diff_member or incomplete_diff_member):
        suggested_w = suggest_se_width_mm(geom, target)
        if suggested_w is not None:
            fixes.append(
                f"把 {stats.net} 在该层的线宽从 {width:.2f} mm 调整到 {suggested_w:.2f} mm，"
                f"阻抗可接近 {target:.0f} Ω"
            )
        else:
            fixes.append(
                f"仅靠调整线宽达不到 {target:.0f} Ω，请调整到参考平面的介质厚度（叠层）"
            )
    if step_bad:
        fixes.append("按实际端点检查过渡段的电长度、反射和回流连续性。")
    if incomplete_diff_member:
        fixes.append("把差分对的另一根线也布通后再检查")
    report_topology = geom.topology
    if stats.cpwg_length_mm > 0.5 * total:
        report_topology = (
            "embedded_cpwg" if geom.topology in {"stripline", "asymmetric_stripline"} else "cpwg"
        )
    check = ImpedanceTraceCheck(
        net=stats.net,
        layer=dom,
        topology=report_topology,
        width_mm=width,
        dielectric_h_mm=geom.h_mm,
        copper_thickness_um=geom.t_mm * 1.0e3,
        er=geom.er,
        z0_ohm=z_mean,
        target_z0_ohm=target,
        deviation_pct=deviation,
        eps_eff=eps_mean,
        length_mm=total,
        delay_ps=stats.delay_ps,
        passed=passed,
        max_step_ohm=step,
        worst_point_mm=(float(worst_pt[0]), float(worst_pt[1])),
        note="；".join(notes),
        suggested_width_mm=suggested_w,
        fix_suggestion="；".join(fixes),
    )
    return check, severity


def _sample_segment(seg: TraceSegment, length: float) -> list[tuple[float, float, float]]:
    """Deterministic midpoint samples ``(x, y, weight_mm)`` along a segment."""
    n = max(1, int(math.ceil(length / _SAMPLE_STEP_MM - 1.0e-9)))
    piece = length / n
    (x0, y0), (x1, y1) = seg.start_mm, seg.end_mm
    return [
        (x0 + (x1 - x0) * (i + 0.5) / n, y0 + (y1 - y0) * (i + 0.5) / n, piece)
        for i in range(n)
    ]


def _build_diff_check(
    ctx: _ScanContext,
    pair_name: str,
    pos: _NetStats,
    neg: _NetStats,
    *,
    tolerance_pct: float,
    max_skew_ps: float,
    min_coupled_ratio: float,
    dp_target_ohm: float | None = None,
    dp_override_protocol: bool = False,
) -> tuple[DiffPairCheck, float]:
    if dp_override_protocol and dp_target_ohm is not None:
        target = float(dp_target_ohm)
    else:
        target = infer_target_diff_impedance_ohm(
            pair_name,
            pos.net,
            neg.net,
            board=ctx.board,
            default_ohm=float(dp_target_ohm) if dp_target_ohm is not None else 100.0,
        )
        cls = ctx.board.net_class(pos.net) or ctx.board.net_class(neg.net)
        if cls and cls.target_zdiff_ohm:
            target = cls.target_zdiff_ohm
    # Layer where the pair runs together the longest.
    shared_layers = sorted(set(pos.layer_lengths) & set(neg.layer_lengths))
    if shared_layers:
        layer = sorted(
            shared_layers,
            key=lambda ly: (-round(min(pos.layer_lengths[ly], neg.layer_lengths[ly]), 6), ly),
        )[0]
    else:
        layer = pos.dominant_layer
    geom = ctx.geometry(layer)

    # Sample the shorter net against its partner (fraction of shorter net that is coupled).
    short, other = (pos, neg) if pos.total_length_mm <= neg.total_length_mm else (neg, pos)
    partner_by_layer: dict[str, tuple[STRtree, list[TraceSegment]]] = {}
    for ly in sorted(set(other.layer_lengths)):
        lines: list[LineString] = []
        partners = []
        for seg in other.segments:
            if seg.layer == ly:
                lines.append(LineString([seg.start_mm, seg.end_mm]))
                partners.append(seg)
        partner_by_layer[ly] = (STRtree(lines), partners)

    total_w = 0.0
    coupled_w = 0.0
    z_even_acc = 0.0
    z_odd_acc = 0.0
    gap_acc = 0.0
    width_acc = 0.0
    worst_dev = -1.0
    worst_pt: tuple[float, float] = _midpoint(short.segments[0])
    outside_mm = 0.0
    worst_z = 0.0
    z_min, z_max = math.inf, -math.inf

    seg_samples_and_hits: list[
        tuple[TraceSegment, list[tuple[float, float, float]], dict[int, tuple[int, float]]]
    ] = []
    coupled_xs_to_prefetch: list[Any] = []
    coupled_by_geometry = {}
    for seg, length in zip(short.segments, short.lengths, strict=True):
        samples = _sample_segment(seg, length)
        window = max(5.0 * seg.width_mm, 1.5)
        partner = partner_by_layer.get(seg.layer)

        nearest_idx: dict[int, tuple[int, float]] = {}
        if partner is not None:
            tree = partner[0]
            pts = [Point(x, y) for x, y, _ in samples]
            # A crossing or a close endpoint is not a coupled transmission line.
            # Use the same parallelism threshold as diff_geometry_rules and require
            # the sample to project onto the partner's actual segment.
            dx = seg.end_mm[0] - seg.start_mm[0]
            dy = seg.end_mm[1] - seg.start_mm[1]
            seg_chord = math.hypot(dx, dy)
            for s_i, t_i in tree.query(pts, predicate="dwithin", distance=window).T.tolist():
                candidate = partner[1][t_i]
                x0, y0 = candidate.start_mm
                vx, vy = candidate.end_mm[0] - x0, candidate.end_mm[1] - y0
                run = math.hypot(vx, vy)
                if not run or not seg_chord or abs(dx * vx + dy * vy) < 0.96 * seg_chord * run:
                    continue
                x, y, _ = samples[s_i]
                if not 0 <= (x - x0) * vx + (y - y0) * vy <= run * run:
                    continue
                dist = abs((x - x0) * vy - (y - y0) * vx) / run
                if s_i not in nearest_idx or (dist, t_i) < nearest_idx[s_i][::-1]:
                    nearest_idx[s_i] = (t_i, dist)
            if ctx.solver != "formula":
                for s_i in nearest_idx:
                    t_i, center_dist = nearest_idx[s_i]
                    w_partner = partner[1][t_i].width_mm
                    w_avg = 0.5 * (seg.width_mm + w_partner)
                    gap = max(center_dist - w_avg, 0.0)
                    if gap > 0:
                        coupled_xs_to_prefetch.append(
                            ctx._extract_field_section(seg, round(gap, 3) or gap, w_partner)
                        )
        seg_samples_and_hits.append((seg, samples, nearest_idx))

    if coupled_xs_to_prefetch:
        ctx.prefetch_field_sections(coupled_xs_to_prefetch)

    for seg, samples, nearest_idx in seg_samples_and_hits:
        z0_self, _ = ctx.z0(seg.layer, seg.width_mm)
        seg_geom = ctx.geometry(seg.layer)
        partner = partner_by_layer.get(seg.layer)

        for s_i, (x, y, wt) in enumerate(samples):
            total_w += wt
            hit = nearest_idx.get(s_i)
            if hit is not None and partner is not None:
                t_i, center_dist = hit
                w_partner = partner[1][t_i].width_mm
                w_avg = 0.5 * (seg.width_mm + w_partner)
                gap = max(center_dist - w_avg, 0.0)
                if gap > 0 and (m := ctx.field_section(seg, round(gap, 3) or gap, w_partner)):
                    z_even, z_odd, z_diff = m["z_even_ohm"], m["z_odd_ohm"], m["z_diff_ohm"]
                else:
                    key = (seg.layer, w_avg, gap)
                    if key not in coupled_by_geometry:
                        coupled_by_geometry[key] = seg_geom.coupled(w_avg, gap)
                    z_even, z_odd, z_diff, _ = coupled_by_geometry[key]
                coupled_w += wt
                gap_acc += gap * wt
                width_acc += w_avg * wt
            else:
                z_even = z_odd = z0_self
                z_diff = 2.0 * z0_self
            z_even_acc += z_even * wt
            z_odd_acc += z_odd * wt
            dev = abs(z_diff - target)
            z_min, z_max = min(z_min, z_diff), max(z_max, z_diff)
            if dev > tolerance_pct * target / 100:
                outside_mm += wt
            if dev > worst_dev + 1.0e-9:
                worst_z = z_diff
                worst_dev = dev
                worst_pt = (x, y)

    z_even_m = z_even_acc / total_w
    z_odd_m = z_odd_acc / total_w
    z_diff_m = 2.0 * z_odd_m
    coupled_ratio = coupled_w / total_w if total_w > 0.0 else 0.0
    gap_mm = gap_acc / coupled_w if coupled_w > 0.0 else None
    if coupled_w > 0.0:
        width = width_acc / coupled_w
    else:
        w_num = sum(
            s.width_mm * ln
            for st in (pos, neg)
            for s, ln in zip(st.segments, st.lengths, strict=True)
            if s.layer == layer
        )
        w_den = pos.layer_lengths.get(layer, 0.0) + neg.layer_lengths.get(layer, 0.0)
        width = w_num / w_den if w_den > 0.0 else pos.segments[0].width_mm

    deviation = (z_diff_m - target) / target * 100.0
    length_skew = abs(pos.total_length_mm - neg.total_length_mm)
    delay_skew = abs(pos.delay_ps - neg.delay_ps)

    dev_bad = abs(deviation) > tolerance_pct
    skew_bad = delay_skew > max_skew_ps
    coupling_bad = coupled_ratio < min_coupled_ratio
    notes: list[str] = []
    pad_counts = {net: sum(p.net == net for p in ctx.board.pads) for net in (pos.net, neg.net)}
    multi_endpoint = any(n > 2 for n in pad_counts.values())
    if multi_endpoint:
        notes.append("多焊盘网络。总铜长差无法判断各端点的偏斜，请按源端到每个负载分别测量。")
    if dev_bad:
        notes.append(
            f"差分阻抗 {z_diff_m:.1f} Ω，比目标 {target:.0f} Ω 偏{'高' if deviation > 0 else '低'} "
            f"{abs(deviation):.1f}%"
        )
    if skew_bad:
        notes.append(
            f"两根线延时差 {delay_skew:.1f} ps，超过 {max_skew_ps:.0f} ps"
            f"（长度差 {length_skew:.2f} mm）"
        )
    if coupling_bad:
        notes.append(
            f"只有 {coupled_ratio * 100.0:.0f}% 的长度并行走线"
            f"（要求 ≥{min_coupled_ratio * 100.0:.0f}%），两根线分开走了"
        )
    if geom.note:
        notes.append(geom.note)

    suggested_dw: float | None = None
    dfixes: list[str] = []
    if dev_bad:
        # An inverse textbook section is not a feasible routed pair. Report the
        # sampled extent and leave geometry changes to constrained alternatives.
        dfixes.append(f"采样超差长度 {outside_mm:.2f} mm。比较局部截面、参考铜和通道反射。")
    if skew_bad:
        dfixes.append("按源端和负载端复核分支与传播时延差。")
    if coupling_bad:
        dfixes.append("检查分离区段的回流和邻线耦合。")
    severity = max(
        abs(deviation) / max(tolerance_pct, 1.0e-9),
        delay_skew / max(max_skew_ps, 1.0e-9),
        (min_coupled_ratio - coupled_ratio) / max(min_coupled_ratio, 1.0e-9) * 2.0
        if coupling_bad
        else 0.0,
    )
    check = DiffPairCheck(
        pair_name=pair_name,
        pos_net=pos.net,
        neg_net=neg.net,
        layer=layer,
        topology=geom.topology,
        width_mm=width,
        gap_mm=gap_mm,
        z_even_ohm=z_even_m,
        z_odd_ohm=z_odd_m,
        z_diff_ohm=z_diff_m,
        target_z_diff_ohm=target,
        deviation_pct=deviation,
        pos_length_mm=pos.total_length_mm,
        neg_length_mm=neg.total_length_mm,
        length_skew_mm=length_skew,
        delay_skew_ps=delay_skew,
        max_skew_ps=max_skew_ps,
        coupled_ratio=coupled_ratio,
        passed=not (dev_bad or skew_bad or coupling_bad),
        worst_point_mm=(float(worst_pt[0]), float(worst_pt[1])),
        note="；".join(notes),
        suggested_width_mm=suggested_dw,
        section_stats=dict(
            sampled_mm=round(total_w, 4), outside_mm=round(outside_mm, 4),
            min_ohm=round(z_min, 3), max_ohm=round(z_max, 3), worst_ohm=round(worst_z, 3),
            width_range_mm=[min(s.width_mm for s in (*pos.segments, *neg.segments)),
                            max(s.width_mm for s in (*pos.segments, *neg.segments))],
            scope="shorter_leg_samples", solver=ctx.solver,
            skew_scope="total_net_copper", pad_counts=pad_counts,
            endpoint_review_required=multi_endpoint,
            uncoupled_mm=round(max(0.0, total_w - coupled_w), 4),
        ),
        fix_suggestion="；".join(dfixes),
    )
    return check, severity


def _prepare_board_for_scan(
    board: BoardGeometry,
    *,
    stackup_preset: str | None,
    auto_detect_stackup: bool,
) -> tuple[BoardGeometry, str | None, float, float, float, float]:
    """Optionally apply an explicit or auto-detected JLC stackup preset for scanning."""
    sm_er = DEFAULT_SOLDERMASK_ER
    sm_c1 = DEFAULT_SOLDERMASK_C1_MM
    sm_c2 = DEFAULT_SOLDERMASK_C2_MM
    sm_c3 = DEFAULT_SOLDERMASK_C3_MM

    if stackup_preset is not None:
        sp = _load_stackup_presets_module()
        preset = sp.get_stackup_preset(stackup_preset)
        working = sp.apply_stackup_preset(board, preset.id)
        return (
            working,
            preset.id,
            float(preset.soldermask_er),
            float(preset.soldermask_over_substrate_mm),
            float(preset.soldermask_over_trace_mm),
            float(preset.soldermask_between_traces_mm),
        )

    if not auto_detect_stackup:
        return board, None, sm_er, sm_c1, sm_c2, sm_c3

    try:
        sp = _load_stackup_presets_module()
    except ImportError:
        return board, None, sm_er, sm_c1, sm_c2, sm_c3

    has_explicit_dielectrics = any(
        ly.kind == "dielectric" and ly.thickness_m > 1.0e-9 for ly in board.stackup
    )
    detection = sp.detect_stackup_preset(board)
    if detection.preset is None:
        return board, None, sm_er, sm_c1, sm_c2, sm_c3

    preset = detection.preset
    sm_er = float(preset.soldermask_er)
    sm_c1 = float(preset.soldermask_over_substrate_mm)
    sm_c2 = float(preset.soldermask_over_trace_mm)
    sm_c3 = float(preset.soldermask_between_traces_mm)

    if not has_explicit_dielectrics and detection.confidence >= 0.5:
        try:
            working = sp.apply_stackup_preset(board, preset.id)
            return working, preset.id, sm_er, sm_c1, sm_c2, sm_c3
        except ValueError:
            return board, preset.id, sm_er, sm_c1, sm_c2, sm_c3

    # Preserve board's explicit dielectric stackup; only tag preset when board explicitly named it.
    board_hint = getattr(board, "stackup_preset", None)
    return (
        board,
        preset.id if board_hint else None,
        sm_er,
        sm_c1,
        sm_c2,
        sm_c3,
    )


def scan_board_impedance(
    board: BoardGeometry,
    *,
    nets: Sequence[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    dp_target_ohm: float | None = None,
    dp_override_protocol: bool = False,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    min_coupled_ratio: float = 0.7,
    stackup_preset: str | None = None,
    auto_detect_stackup: bool = True,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    solver: str = "formula",
    field_backend: str = "auto",
    field_resolution: int = 6,
    include_fab_band: bool = False,
    process: dict | None = None,
) -> BoardImpedanceReport:
    """Full-board quasi-static impedance, impedance-step and diff-pair skew pre-check.

    Candidate nets default to high-speed nets (``is_high_speed_net``) plus members of
    detected differential pairs. Checks are ranked worst-first deterministically and
    truncated to ``top_n`` (``violations_count`` always covers every scanned net).
    """
    if se_target_ohm <= 0.0 or tolerance_pct <= 0.0 or max_skew_ps < 0.0:
        raise ValueError("se_target_ohm/tolerance_pct must be positive, max_skew_ps >= 0.")
    if dp_target_ohm is not None and dp_target_ohm <= 0.0:
        raise ValueError("dp_target_ohm must be positive.")

    working_board, active_preset_id, sm_er, sm_c1, sm_c2, sm_c3 = _prepare_board_for_scan(
        board,
        stackup_preset=stackup_preset,
        auto_detect_stackup=auto_detect_stackup,
    )

    traces_by_net: dict[str, list[TraceSegment]] = {}
    for seg in working_board.traces:
        if not is_unassigned_net_name(seg.net):
            traces_by_net.setdefault(seg.net, []).append(seg)
    routed = sorted(traces_by_net)

    all_board_nets = sorted(
        set(routed)
        | set(working_board.nets)
        | {p.net for p in working_board.pads if p.net}
        | {v.net for v in working_board.vias if v.net}
        | {poly.net for poly in working_board.polygons if poly.net}
    )

    requested: list[str] = []
    if nets is not None:
        requested = sorted({n for n in nets if n})
        candidates = sorted({n for n in requested if n in traces_by_net})
        pairs = detect_differential_pairs(candidates, explicit=True)
        routed_pair_members = {n for _, p, q in pairs for n in (p, q)}
        remaining_nets = sorted(
            (set(all_board_nets) | set(requested)) - routed_pair_members
        )
        unrouted_mate_pairs = detect_differential_pairs(remaining_nets)
    else:
        pairs = detect_differential_pairs(routed)
        routed_pair_members = {n for _, p, q in pairs for n in (p, q)}
        topo_pairs = detect_topology_diff_pairs(working_board, traces_by_net, routed_pair_members)
        if topo_pairs:
            pairs = sorted(
                (*pairs, *topo_pairs),
                key=lambda item: (item[0].upper(), item[1], item[2]),
            )
            routed_pair_members = {n for _, p, q in pairs for n in (p, q)}
        remaining_nets = [n for n in all_board_nets if n not in routed_pair_members]
        unrouted_mate_pairs = detect_differential_pairs(remaining_nets)
        all_pair_members = routed_pair_members | {
            n for _, p, q in unrouted_mate_pairs for n in (p, q)
        }
        candidates = sorted(
            board_high_speed_nets(working_board, routed) | all_pair_members.intersection(routed)
        )

    ctx = _ScanContext(
        working_board,
        default_er,
        include_soldermask=include_soldermask,
        soldermask_er=sm_er,
        soldermask_c1_mm=sm_c1,
        soldermask_c2_mm=sm_c2,
        soldermask_c3_mm=sm_c3,
        etch_factor=DEFAULT_ETCH_FACTOR if include_soldermask else None,
        detect_cpwg=detect_cpwg,
    )
    solver_norm = str(solver).strip().lower() if isinstance(solver, str) else solver
    solver_backend_hint: str | None = None
    if solver_norm == "closed_form":
        solver_norm = "formula"
    elif solver_norm in ("bem", "fdm", "fem", "fvm"):
        solver_backend_hint = solver_norm
        solver_norm = "field_2d"
    if solver_norm not in ("formula", "field_2d", "auto"):
        raise ValueError("Unknown impedance solver")
    ctx.solver = solver_norm
    ctx.field_backend = (
        solver_backend_hint
        if (
            solver_backend_hint is not None
            and (not isinstance(field_backend, str) or field_backend.strip().lower() == "auto")
        )
        else field_backend
    )
    ctx.field_resolution = field_resolution
    if nets is None:
        candidates = sorted(
            set(candidates)
            | {
                n
                for c in working_board.net_classes
                if c.target_z0_ohm or c.target_zdiff_ohm or c.interface_profile
                for n in c.nets
                if n in traces_by_net
            }
        )
    if ctx.solver != "formula":
        ctx.prefetch_field_sections(
            ctx._extract_field_section(sub_seg)
            for net in candidates
            for seg in traces_by_net[net]
            if _seg_length(seg) > 1.0e-9 and seg.width_mm > 0.0
            for sub_seg in ctx.split_segment_for_reference(seg)
        )
    from .xs_field_2d import NoReferenceGround

    stats_by_net: dict[str, _NetStats] = {}
    for index, net in enumerate(candidates):
        study_progress("study_impedance", f"阻抗 · {net}", index, len(candidates))
        try:
            st = _net_stats(ctx, net, traces_by_net[net])
        except NoReferenceGround:
            continue
        if st is not None:
            stats_by_net[net] = st

    active_pairs = [
        (name, p, q) for name, p, q in pairs if p in stats_by_net and q in stats_by_net
    ]
    diff_members = {n for _, p, q in active_pairs for n in (p, q)}

    incomplete_diff_members: set[str] = set()
    incomplete_diff_pairs: list[tuple[str, str, str]] = []
    seen_incomplete_pairs: set[tuple[str, str, str]] = set()
    for name, p, q in (*pairs, *unrouted_mate_pairs):
        p_ok = p in stats_by_net
        q_ok = q in stats_by_net
        if p_ok == q_ok:
            continue
        present, missing = (p, q) if p_ok else (q, p)
        if missing not in traces_by_net or (nets is None) or (missing in candidates):
            incomplete_diff_members.add(present)
            entry_key = (name, present, missing)
            if entry_key not in seen_incomplete_pairs:
                seen_incomplete_pairs.add(entry_key)
                incomplete_diff_pairs.append(entry_key)
    incomplete_diff_pairs.sort(key=lambda item: (item[0].upper(), item[0], item[1], item[2]))

    se_ranked: list[tuple[ImpedanceTraceCheck, float]] = []
    for net in sorted(stats_by_net):
        check_solver_cancelled()
        se_ranked.append(
            _build_se_check(
                ctx,
                stats_by_net[net],
                target=(
                    getattr(working_board.net_class(net), "target_z0_ohm", None) or se_target_ohm
                ),
                tolerance_pct=tolerance_pct,
                diff_member=net in diff_members,
                incomplete_diff_member=net in incomplete_diff_members,
            )
        )

    dp_ranked: list[tuple[DiffPairCheck, float]] = []
    for name, p, q in active_pairs:
        check_solver_cancelled()
        try:
            dp_ranked.append(
                _build_diff_check(
                    ctx,
                    name,
                    stats_by_net[p],
                    stats_by_net[q],
                    tolerance_pct=tolerance_pct,
                    max_skew_ps=max_skew_ps,
                    min_coupled_ratio=min_coupled_ratio,
                    dp_target_ohm=dp_target_ohm,
                    dp_override_protocol=dp_override_protocol,
                )
            )
        except NoReferenceGround:
            continue

    se_ranked.sort(key=lambda it: (it[0].passed, -round(it[1], 6), it[0].net, it[0].layer))
    dp_ranked.sort(
        key=lambda it: (it[0].passed, -round(it[1], 6), it[0].pair_name, it[0].pos_net)
    )
    se_all = [c for c, _ in se_ranked]
    dp_all = [c for c, _ in dp_ranked]
    violations = sum(1 for c in se_all if not c.passed) + sum(1 for c in dp_all if not c.passed)

    from eprjphys.core.accuracy_catalog import tags

    from .fab_tolerance import fab_band

    for check in [*se_all, *dp_all]:
        diff = isinstance(check, DiffPairCheck)
        names = (check.pos_net, check.neg_net) if diff else (check.net,)
        level = next(
            (ctx.levels[n, diff] for n in names if (n, diff) in ctx.levels), "formula_microstrip"
        )
        geom = ctx.geometry(check.layer)
        check.model = tags(
            level,
            "preset" if active_preset_id else "estimate" if geom.inferred else "board",
            active_preset_id or "Board stackup",
        )
        if include_fab_band and (not diff or check.gap_mm is not None):
            check.fab_band = fab_band(
                geom,
                check.width_mm,
                check.target_z_diff_ohm if diff else check.target_z0_ohm,
                nominal=check.z_diff_ohm if diff else check.z0_ohm,
                gap_mm=check.gap_mm if diff else None,
                tolerance_pct=tolerance_pct,
                **(process or {}),
            )
    se_kept, se_omitted = truncate_top_n(se_all, top_n)
    dp_kept, dp_omitted = truncate_top_n(dp_all, top_n)
    has_checks = bool(se_all or dp_all)
    unresolved_nets = {n for n, _ in ctx.unresolved}
    missing_requested = (
        [n for n in requested if n not in stats_by_net and n not in unresolved_nets]
        if nets is not None
        else []
    )
    incomplete_diff_unresolved: list[dict[str, Any]] = []
    for pair_name, present, missing in incomplete_diff_pairs:
        is_unrouted = missing not in traces_by_net
        reason = (
            f"Incomplete differential pair {pair_name}: {present} routed, {missing} unrouted"
            if is_unrouted
            else f"Incomplete differential pair {pair_name}: {present} routed, {missing} unresolved"
        )
        fix_suggestion = (
            f"请补齐差分对 {pair_name} 的另一根线 {missing} 后复测"
            if is_unrouted
            else f"请修复差分对 {pair_name} 配对网络 {missing} 的未解决截面问题后复测"
        )
        incomplete_diff_unresolved.append(
            {
                "available": False,
                "kind": "incomplete_diff_pair",
                "pair_name": pair_name,
                "routed_net": present,
                "missing_net": missing,
                "net": present,
                "layer": stats_by_net[present].dominant_layer,
                "reason": reason,
                "fix_suggestion": fix_suggestion,
            }
        )
    unresolved_sections = [
        *[ctx.unresolved[k] for k in sorted(ctx.unresolved)],
        *incomplete_diff_unresolved,
    ]
    notes: list[str] = []
    if not stats_by_net:
        summary = summarize_unassigned_copper(working_board)
        notes.append(
            summary.warning if summary.is_mostly_unassigned else "没有找到已布线的高速网络"
        )
    if missing_requested:
        notes.append("指定网络缺失或未布线：" + "、".join(missing_requested))
    if ctx.unresolved:
        notes.append("No reference ground: " + ", ".join(n for n, _ in sorted(ctx.unresolved)))
    if incomplete_diff_pairs:
        pair_desc = "、".join(
            f"{pair_name}（已布线 {present}，缺失 {missing}）"
            for pair_name, present, missing in incomplete_diff_pairs
        )
        notes.append(f"差分对不完整：{pair_desc}；请补齐缺失配对网络布线后复测")
    if ctx.ignored_pours:
        notes.append(
            "截面忽略与信号线重叠的覆铜，请核对实际避让和短路："
            + "、".join(sorted(ctx.ignored_pours))
        )
    if se_omitted or dp_omitted:
        notes.append(f"另有 {se_omitted} 条单端线、{dp_omitted} 对差分线未列出")

    return BoardImpedanceReport(
        board_name=working_board.name,
        scanned_nets=sorted(stats_by_net),
        single_ended_checks=se_kept,
        diff_pair_checks=dp_kept,
        violations_count=violations,
        passed=has_checks and not missing_requested and violations == 0 and not unresolved_sections,
        unresolved_sections=unresolved_sections,
        stackup_inferred_er=_stackup_mean_er(working_board, default_er),
        note="；".join(notes),
        stackup_preset=active_preset_id,
        include_soldermask=include_soldermask,
    )


_resolve_layer_transmission_geometry = resolve_layer_transmission_geometry


__all__ = [
    "DEFAULT_ETCH_FACTOR",
    "DEFAULT_SOLDERMASK_C1_MM",
    "DEFAULT_SOLDERMASK_C2_MM",
    "DEFAULT_SOLDERMASK_C3_MM",
    "DEFAULT_SOLDERMASK_ER",
    "MIL_TO_MM",
    "SPEED_OF_LIGHT_M_S",
    "BoardImpedanceReport",
    "DiffPairCheck",
    "ImpedanceTraceCheck",
    "JlcImpedanceResult",
    "LayerTransmissionGeometry",
    "calculate_jlc_impedance",
    "coated_microstrip_z0_ohm",
    "cpwg_diff_impedance",
    "cpwg_z0_ohm",
    "detect_differential_pairs",
    "edge_coupled_diff_impedance",
    "etch_trapezoid_widths_mm",
    "infer_target_diff_impedance_ohm",
    "microstrip_z0_ohm",
    "propagation_delay_ps",
    "resolve_layer_transmission_geometry",
    "scan_board_impedance",
    "solve_jlc_trace_width",
    "stripline_z0_ohm",
]
