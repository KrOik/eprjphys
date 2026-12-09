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
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point

from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
from eprjphys.core.payload import (
    PREC_MM,
    PREC_RATIO,
    compact_value,
    quantize_float,
    truncate_top_n,
)
from eprjphys.solvers.return_path import is_high_speed_net

SPEED_OF_LIGHT_M_S: float = 299_792_458.0

DEFAULT_COPPER_THICKNESS_MM: float = 0.035
DEFAULT_BOARD_THICKNESS_MM: float = 1.6
DEFAULT_OUTER_PREPREG_MM: float = 0.2
_MIN_DIELECTRIC_MM: float = 0.05
_MIN_WIDTH_MM: float = 1.0e-4
_SYMMETRY_REL_TOL: float = 0.05
_ENDPOINT_DECIMALS: int = 3
_SAMPLE_STEP_MM: float = 0.5
_PREC_OHM: int = 3
_PREC_PS: int = 3

_GND_NET_RE = re.compile(r"^(?:A|D|P|S)?GND\w*$|^VSS\w*$|^COM$", re.I)
_POWER_NET_RE = re.compile(
    r"^(?:V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE)|[+-]?\d+(?:[._V]\d*)?V\d*|P\d+V\d*)",
    re.I,
)

# Differential-pair naming families, evaluated in priority order.
# Each regex exposes groups ``pre`` (pair base), ``pol`` (polarity token), ``suf`` (lane digits).
_DIFF_FAMILIES: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    # D+/D-, LVDS_CLK+/LVDS_CLK-
    ("pm_sign", re.compile(r"^(?P<pre>.+?)(?P<pol>[+-])(?P<suf>)$"), "+", "-"),
    # USB_DP/USB_DM, DP/DM, USB_DP1/USB_DM1
    ("dp_dm", re.compile(r"^(?P<pre>.*D)(?P<pol>[PM])(?P<suf>\d*)$", re.I), "P", "M"),
    # _P/_N, TXP/TXN, RXP/RXN, _DP/_DN, CLKP/CLKN
    (
        "p_n",
        re.compile(
            r"^(?P<pre>.*(?:[_\-.]|TX|RX|CLK|D|DQS\d*))(?P<pol>[PN])(?P<suf>\d*)$",
            re.I,
        ),
        "P",
        "N",
    ),
)

_USB_TOKEN_RE = re.compile(r"USB|SSTX|SSRX", re.I)
_HUNDRED_OHM_TOKEN_RE = re.compile(
    r"ETH|RGMII|SGMII|HDMI|PCIE|MIPI|LVDS|CSI|DSI|DDR|SERDES", re.I
)
# Bare USB 2.0 data pair names: "D" (from D+/D-), "DP/DM", "D+/D-", "<prefix>_D".
_USB_DATA_PAIR_RE = re.compile(r"^(?:.*[_\-])?D$|^D[P+]/D[M\-]$", re.I)
_USB_DP_SUFFIX_RE = re.compile(r"(?:^|[_\-.\d])DP\d*$", re.I)
_USB_DM_SUFFIX_RE = re.compile(r"(?:^|[_\-.\d])DM\d*$", re.I)
_USB_DPLUS_SUFFIX_RE = re.compile(r"(?:^|[_\-.\d])D\+$", re.I)
_USB_DMINUS_SUFFIX_RE = re.compile(r"(?:^|[_\-.\d])D-$", re.I)
# Active-low DC control nets ending in _N without a _P differential partner.
_ACTIVE_LOW_CONTROL_NET_RE = re.compile(
    r"(?:^|[_\-\s/])(?:EN|RST|RESET|INT|IRQ|CS|FAULT|PG|SHDN|ALERT|WP|OE)\d*_N$",
    re.I,
)


# ---------------------------------------------------------------------------
# Analytical primitives
# ---------------------------------------------------------------------------
def _thickness_corrected_width(w_mm: float, h_mm: float, t_mm: float) -> float:
    """IPC-2141 / Wheeler finite-thickness effective width (safe for thin traces)."""
    if t_mm <= 1.0e-9:
        return w_mm
    ratio = 2.0 * h_mm / t_mm
    log_term = math.log(ratio) if ratio > 1.0 else 0.0
    return w_mm + (t_mm / math.pi) * (1.0 + log_term)


def _validate_positive(**values: float) -> None:
    for name, val in values.items():
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"{name} must be a finite positive number, got {val!r}.")


def microstrip_z0_ohm(
    w_mm: float,
    h_mm: float,
    t_mm: float,
    er: float = 4.2,
) -> tuple[float, float]:
    """Hammerstad-Jensen microstrip ``(z0_ohm, eps_eff)`` with thickness correction."""
    _validate_positive(w_mm=w_mm, h_mm=h_mm, er=er)
    if not math.isfinite(t_mm) or t_mm < 0.0:
        raise ValueError(f"t_mm must be a finite non-negative number, got {t_mm!r}.")

    w_eff = _thickness_corrected_width(w_mm, h_mm, t_mm)
    u = w_eff / h_mm

    a = (
        1.0
        + math.log((u**4 + (u / 52.0) ** 2) / (u**4 + 0.432)) / 49.0
        + math.log(1.0 + (u / 18.1) ** 3) / 18.7
    )
    b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    eps_eff = (er + 1.0) / 2.0 + (er - 1.0) / 2.0 * (1.0 + 10.0 / u) ** (-a * b)

    f_u = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / u) ** 0.7528))
    z0_air = 60.0 * math.log(f_u / u + math.sqrt(1.0 + (2.0 / u) ** 2))
    return z0_air / math.sqrt(eps_eff), eps_eff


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

    if h1_mm is None:
        return _symmetric_stripline_z0(w_mm, b_mm, t_mm, er), float(er)

    h2_mm = b_mm - t_mm - h1_mm
    if h1_mm <= 0.0 or h2_mm <= 0.0:
        raise ValueError(
            f"Asymmetric stripline requires 0 < h1 < b - t, got h1={h1_mm!r}, b={b_mm!r}."
        )
    z1 = _symmetric_stripline_z0(w_mm, 2.0 * h1_mm + t_mm, t_mm, er)
    z2 = _symmetric_stripline_z0(w_mm, 2.0 * h2_mm + t_mm, t_mm, er)
    return 2.0 * z1 * z2 / (z1 + z2), float(er)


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
) -> tuple[float, float, float, float]:
    """Edge-coupled pair ``(z_even_ohm, z_odd_ohm, z_diff_ohm, eps_eff)``.

    ``topology`` is ``"microstrip"`` or ``"stripline"`` / ``"asymmetric_stripline"``.
    For stripline, ``b_mm`` defaults to ``2 h + t`` (symmetric) and ``h1_mm`` selects
    an offset geometry. Guarantees ``z_odd < z0 < z_even`` and ``z_diff -> 2 z0``
    monotonically as ``s`` grows.
    """
    if not math.isfinite(s_mm) or s_mm < 0.0:
        raise ValueError(f"s_mm must be a finite non-negative number, got {s_mm!r}.")
    topo = topology.strip().lower()
    if topo == "microstrip":
        z0, eps_eff = microstrip_z0_ohm(w_mm, h_mm, t_mm, er)
        k_c = 0.48 * math.exp(-0.96 * s_mm / h_mm)
    elif topo in {"stripline", "asymmetric_stripline"}:
        _validate_positive(h_mm=h_mm)
        b_val = b_mm if b_mm is not None else 2.0 * h_mm + t_mm
        z0, eps_eff = stripline_z0_ohm(w_mm, b_val, t_mm, er, h1_mm)
        k_c = 0.347 * math.exp(-2.9 * s_mm / b_val)
    else:
        raise ValueError(f"Unsupported topology {topology!r}.")
    z_odd = z0 * (1.0 - k_c)
    z_even = z0 * z0 / z_odd
    return z_even, z_odd, 2.0 * z_odd, eps_eff


def propagation_delay_ps(length_mm: float, eps_eff: float) -> float:
    """Exact TEM / quasi-TEM propagation delay ``length / (c / sqrt(eps_eff))`` in ps."""
    if eps_eff <= 0.0 or not math.isfinite(eps_eff):
        raise ValueError(f"eps_eff must be positive, got {eps_eff!r}.")
    return (length_mm * 1.0e-3) / (SPEED_OF_LIGHT_M_S / math.sqrt(eps_eff)) * 1.0e12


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

    def z0(self, width_mm: float) -> tuple[float, float]:
        w = max(width_mm, _MIN_WIDTH_MM)
        if self.topology == "microstrip":
            return microstrip_z0_ohm(w, self.h_mm, self.t_mm, self.er)
        assert self.b_mm is not None
        h1 = self.h1_mm if self.topology == "asymmetric_stripline" else None
        return stripline_z0_ohm(w, self.b_mm, self.t_mm, self.er, h1)

    def coupled(self, width_mm: float, gap_mm: float) -> tuple[float, float, float, float]:
        w = max(width_mm, _MIN_WIDTH_MM)
        return edge_coupled_diff_impedance(
            w,
            max(gap_mm, 0.0),
            self.h_mm,
            self.t_mm,
            self.er,
            topology=self.topology,
            b_mm=self.b_mm,
            h1_mm=self.h1_mm if self.topology == "asymmetric_stripline" else None,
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


def _resolve_layer_transmission_geometry(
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
            note="layer missing from stackup; assumed outer 1 oz FR4 microstrip",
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
    note = "dielectric spacing synthesized (FR4 defaults)" if inferred else ""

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

    (ref_a, h_a), (ref_b, h_b) = gaps
    h1 = min(h_a, h_b)
    h2 = max(h_a, h_b)
    b_mm = h_a + h_b + t_mm
    symmetric = (h2 - h1) <= _SYMMETRY_REL_TOL * h2
    return LayerTransmissionGeometry(
        layer=layer_name,
        topology="stripline" if symmetric else "asymmetric_stripline",
        t_mm=t_mm,
        h_mm=h1 if not symmetric else 0.5 * (h_a + h_b),
        er=er,
        b_mm=b_mm,
        h1_mm=h1,
        h2_mm=h2,
        reference_layers=(ref_a, ref_b),
        inferred=inferred,
        note=note,
    )


# ---------------------------------------------------------------------------
# Differential pair detection & targets
# ---------------------------------------------------------------------------
def _is_reference_like(net: str) -> bool:
    return bool(_GND_NET_RE.match(net) or _POWER_NET_RE.match(net))


def detect_differential_pairs(net_names: Sequence[str]) -> list[tuple[str, str, str]]:
    """Pair complementary nets into sorted ``(pair_name, pos_net, neg_net)`` tuples.

    Supports ``_P/_N``, ``+/-``, ``DP/DM``, ``D+/D-``, ``TXP/TXN``, ``RXP/RXN``,
    ``_DP/_DN`` and ``CLKP/CLKN`` (case-insensitive). Each net is used at most once;
    power and ground nets are ignored.
    """
    names = sorted({n for n in net_names if n and not _is_reference_like(n)})
    used: set[str] = set()
    pairs: list[tuple[str, str, str]] = []

    for family, pattern, pos_tok, neg_tok in _DIFF_FAMILIES:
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

    pairs.sort(key=lambda item: (item[0].upper(), item[1], item[2]))
    return pairs


def _is_active_low_control_net(net: str) -> bool:
    """Return True for active-low DC control nets (e.g. EN_N, RST_N, *_CS_N)."""
    return bool(_ACTIVE_LOW_CONTROL_NET_RE.search(net.strip()))


def infer_target_diff_impedance_ohm(
    pair_name: str,
    pos_net: str = "",
    neg_net: str = "",
) -> float:
    """90 ohm for USB data pairs, 100 ohm for ETH/HDMI/PCIe/MIPI/LVDS/DDR/SerDes & default."""
    name = pair_name.strip()
    pos = pos_net.strip()
    neg = neg_net.strip()
    combined = " ".join(part for part in (name, pos, neg) if part)
    if _USB_TOKEN_RE.search(combined):
        return 90.0
    if _HUNDRED_OHM_TOKEN_RE.search(combined):
        return 100.0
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
    return 100.0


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
        "passed": bool(c.passed),
        "worst_point_mm": _q_point(c.worst_point_mm),
        "note": c.note,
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
            "single_ended": [_se_check_dict(c) for c in se_kept],
            "diff_pairs": [_dp_check_dict(c) for c in dp_kept],
            "single_ended_omitted": se_omitted,
            "diff_pairs_omitted": dp_omitted,
            "note": self.note,
        }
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
    return math.hypot(seg.end_mm[0] - seg.start_mm[0], seg.end_mm[1] - seg.start_mm[1])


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


class _ScanContext:
    """Per-scan caches for layer geometry and per-(layer, width) impedance."""

    def __init__(self, board: BoardGeometry, default_er: float) -> None:
        self.board = board
        self.default_er = default_er
        self._geom: dict[str, LayerTransmissionGeometry] = {}
        self._z0: dict[tuple[str, float], tuple[float, float]] = {}

    def geometry(self, layer: str) -> LayerTransmissionGeometry:
        geom = self._geom.get(layer)
        if geom is None:
            geom = _resolve_layer_transmission_geometry(self.board, layer, self.default_er)
            self._geom[layer] = geom
        return geom

    def z0(self, layer: str, width_mm: float) -> tuple[float, float]:
        key = (layer, round(width_mm, 6))
        val = self._z0.get(key)
        if val is None:
            val = self.geometry(layer).z0(width_mm)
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


def _net_stats(ctx: _ScanContext, net: str, segs: Sequence[TraceSegment]) -> _NetStats | None:
    kept: list[TraceSegment] = []
    lengths: list[float] = []
    z0s: list[float] = []
    eps: list[float] = []
    layer_len: dict[str, float] = {}
    delay = 0.0
    for seg in segs:
        length = _seg_length(seg)
        if length <= 1.0e-9 or seg.width_mm <= 0.0:
            continue
        z0, eps_eff = ctx.z0(seg.layer, seg.width_mm)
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
        notes.append("diff-pair member; impedance judged by differential check")
    elif incomplete_diff_member:
        passed = not step_bad
        notes.append("incomplete differential pair (mate unrouted)")
    else:
        passed = not (dev_bad or step_bad)
        if dev_bad:
            notes.append(
                f"Z0 {z_mean:.1f} ohm deviates {deviation:+.1f}% from {target:.1f} ohm"
            )
    if step_bad:
        notes.append(f"impedance step {step:.1f} ohm (width/layer change)")
    if geom.note:
        notes.append(geom.note)

    severity = max(
        0.0
        if (diff_member or incomplete_diff_member)
        else abs(deviation) / max(tolerance_pct, 1.0e-9),
        step / max(step_limit, 1.0e-9),
    )
    check = ImpedanceTraceCheck(
        net=stats.net,
        layer=dom,
        topology=geom.topology,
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
        note="; ".join(notes),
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
) -> tuple[DiffPairCheck, float]:
    target = infer_target_diff_impedance_ohm(pair_name, pos.net, neg.net)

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
    partner_by_layer: dict[str, tuple[STRtree, list[float]]] = {}
    for ly in sorted(set(other.layer_lengths)):
        lines: list[LineString] = []
        widths: list[float] = []
        for seg in other.segments:
            if seg.layer == ly:
                lines.append(LineString([seg.start_mm, seg.end_mm]))
                widths.append(seg.width_mm)
        partner_by_layer[ly] = (STRtree(lines), widths)

    total_w = 0.0
    coupled_w = 0.0
    z_even_acc = 0.0
    z_odd_acc = 0.0
    gap_acc = 0.0
    width_acc = 0.0
    worst_dev = -1.0
    worst_pt: tuple[float, float] = _midpoint(short.segments[0])

    for seg, length in zip(short.segments, short.lengths, strict=True):
        samples = _sample_segment(seg, length)
        z0_self, _ = ctx.z0(seg.layer, seg.width_mm)
        seg_geom = ctx.geometry(seg.layer)
        window = max(5.0 * seg.width_mm, 1.5)
        partner = partner_by_layer.get(seg.layer)

        nearest_idx: dict[int, tuple[int, float]] = {}
        if partner is not None:
            tree = partner[0]
            pts = [Point(x, y) for x, y, _ in samples]
            idx_arr, dist_arr = tree.query_nearest(
                pts, max_distance=window, return_distance=True, all_matches=False
            )
            for (s_i, t_i), dist in zip(idx_arr.T.tolist(), dist_arr.tolist(), strict=True):
                if s_i not in nearest_idx or dist < nearest_idx[s_i][1]:
                    nearest_idx[s_i] = (int(t_i), float(dist))

        for s_i, (x, y, wt) in enumerate(samples):
            total_w += wt
            hit = nearest_idx.get(s_i)
            if hit is not None and partner is not None:
                t_i, center_dist = hit
                w_partner = partner[1][t_i]
                w_avg = 0.5 * (seg.width_mm + w_partner)
                gap = max(center_dist - w_avg, 0.0)
                z_even, z_odd, z_diff, _ = seg_geom.coupled(w_avg, gap)
                coupled_w += wt
                gap_acc += gap * wt
                width_acc += w_avg * wt
            else:
                z_even = z_odd = z0_self
                z_diff = 2.0 * z0_self
            z_even_acc += z_even * wt
            z_odd_acc += z_odd * wt
            dev = abs(z_diff - target)
            if dev > worst_dev + 1.0e-9:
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
    if dev_bad:
        notes.append(
            f"Zdiff {z_diff_m:.1f} ohm deviates {deviation:+.1f}% from {target:.0f} ohm"
        )
    if skew_bad:
        notes.append(
            f"delay skew {delay_skew:.1f} ps > {max_skew_ps:.1f} ps "
            f"(length mismatch {length_skew:.2f} mm)"
        )
    if coupling_bad:
        notes.append(
            f"only {coupled_ratio * 100.0:.0f}% coupled (< {min_coupled_ratio * 100.0:.0f}%); "
            "pair gap widens / runs uncoupled"
        )
    if geom.note:
        notes.append(geom.note)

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
        note="; ".join(notes),
    )
    return check, severity


def scan_board_impedance(
    board: BoardGeometry,
    *,
    nets: Sequence[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    min_coupled_ratio: float = 0.7,
) -> BoardImpedanceReport:
    """Full-board quasi-static impedance, impedance-step and diff-pair skew pre-check.

    Candidate nets default to high-speed nets (``is_high_speed_net``) plus members of
    detected differential pairs. Checks are ranked worst-first deterministically and
    truncated to ``top_n`` (``violations_count`` always covers every scanned net).
    """
    if se_target_ohm <= 0.0 or tolerance_pct <= 0.0 or max_skew_ps < 0.0:
        raise ValueError("se_target_ohm/tolerance_pct must be positive, max_skew_ps >= 0.")

    traces_by_net: dict[str, list[TraceSegment]] = {}
    for seg in board.traces:
        if seg.net:
            traces_by_net.setdefault(seg.net, []).append(seg)
    routed = sorted(traces_by_net)

    all_board_nets = sorted(
        set(routed)
        | set(board.nets)
        | {p.net for p in board.pads if p.net}
        | {v.net for v in board.vias if v.net}
        | {poly.net for poly in board.polygons if poly.net}
    )

    if nets is not None:
        requested = sorted({n for n in nets if n})
        candidates = sorted({n for n in requested if n in traces_by_net})
        pairs = detect_differential_pairs(candidates)
        routed_pair_members = {n for _, p, q in pairs for n in (p, q)}
        remaining_nets = sorted(
            (set(all_board_nets) | set(requested)) - routed_pair_members
        )
        unrouted_mate_pairs = detect_differential_pairs(remaining_nets)
    else:
        pairs = detect_differential_pairs(routed)
        routed_pair_members = {n for _, p, q in pairs for n in (p, q)}
        remaining_nets = [n for n in all_board_nets if n not in routed_pair_members]
        unrouted_mate_pairs = detect_differential_pairs(remaining_nets)
        all_pair_members = routed_pair_members | {
            n for _, p, q in unrouted_mate_pairs for n in (p, q)
        }
        candidates = sorted(
            n
            for n in routed
            if n in all_pair_members
            or (is_high_speed_net(n, board) and not _is_active_low_control_net(n))
        )

    ctx = _ScanContext(board, default_er)
    stats_by_net: dict[str, _NetStats] = {}
    for net in candidates:
        st = _net_stats(ctx, net, traces_by_net[net])
        if st is not None:
            stats_by_net[net] = st

    active_pairs = [
        (name, p, q) for name, p, q in pairs if p in stats_by_net and q in stats_by_net
    ]
    diff_members = {n for _, p, q in active_pairs for n in (p, q)}

    incomplete_diff_members: set[str] = set()
    for _, p, q in (*pairs, *unrouted_mate_pairs):
        p_ok = p in stats_by_net
        q_ok = q in stats_by_net
        if p_ok == q_ok:
            continue
        present, missing = (p, q) if p_ok else (q, p)
        if missing not in traces_by_net or (nets is None) or (missing in candidates):
            incomplete_diff_members.add(present)

    se_ranked: list[tuple[ImpedanceTraceCheck, float]] = []
    for net in sorted(stats_by_net):
        se_ranked.append(
            _build_se_check(
                ctx,
                stats_by_net[net],
                target=se_target_ohm,
                tolerance_pct=tolerance_pct,
                diff_member=net in diff_members,
                incomplete_diff_member=net in incomplete_diff_members,
            )
        )

    dp_ranked: list[tuple[DiffPairCheck, float]] = []
    for name, p, q in active_pairs:
        dp_ranked.append(
            _build_diff_check(
                ctx,
                name,
                stats_by_net[p],
                stats_by_net[q],
                tolerance_pct=tolerance_pct,
                max_skew_ps=max_skew_ps,
                min_coupled_ratio=min_coupled_ratio,
            )
        )

    se_ranked.sort(key=lambda it: (it[0].passed, -round(it[1], 6), it[0].net, it[0].layer))
    dp_ranked.sort(
        key=lambda it: (it[0].passed, -round(it[1], 6), it[0].pair_name, it[0].pos_net)
    )
    se_all = [c for c, _ in se_ranked]
    dp_all = [c for c, _ in dp_ranked]
    violations = sum(1 for c in se_all if not c.passed) + sum(1 for c in dp_all if not c.passed)

    se_kept, se_omitted = truncate_top_n(se_all, top_n)
    dp_kept, dp_omitted = truncate_top_n(dp_all, top_n)
    notes: list[str] = []
    if not stats_by_net:
        notes.append("no routed high-speed nets found")
    if se_omitted or dp_omitted:
        notes.append(f"omitted {se_omitted} single-ended / {dp_omitted} diff-pair checks")

    return BoardImpedanceReport(
        board_name=board.name,
        scanned_nets=sorted(stats_by_net),
        single_ended_checks=se_kept,
        diff_pair_checks=dp_kept,
        violations_count=violations,
        passed=violations == 0,
        stackup_inferred_er=_stackup_mean_er(board, default_er),
        note="; ".join(notes),
    )


__all__ = [
    "SPEED_OF_LIGHT_M_S",
    "BoardImpedanceReport",
    "DiffPairCheck",
    "ImpedanceTraceCheck",
    "LayerTransmissionGeometry",
    "detect_differential_pairs",
    "edge_coupled_diff_impedance",
    "infer_target_diff_impedance_ohm",
    "microstrip_z0_ohm",
    "propagation_delay_ps",
    "scan_board_impedance",
    "stripline_z0_ohm",
]
