"""BOM-aware passive branches and a load-pad screen for synthesis, never a signoff model."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, replace

import numpy as np

from eprjphys.core.capacitor_derating import resolve_capacitor_derating
from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.passive_fields import matches_capacitor_site
from eprjphys.solvers.gnd_decap_helpers import auto_detect_decaps
from eprjphys.solvers.gnd_return import (
    DecapElement,
    parse_capacitance_farads,
)

# Engineering fits to TDK's characterization plots, not guaranteed vendor parameters.
# See docs/design/joint-synthesis.md for provenance and the series-RLC fit convention.
TDK_FITS = {
    "C1005X7R1C104K050BC": dict(
        manufacturer="TDK",
        package="0402",
        nominal_f=100e-9,
        rated_v=16,
        dielectric="X7R",
        esr_ohm=0.018,
        esl_h=0.57e-9,
        bias_curve=[[0, 1], [3 / 16, 0.92], [5 / 16, 0.83], [10 / 16, 0.58], [1, 0.35]],
    ),
    "C1005X5R1V155K050BC": dict(
        manufacturer="TDK",
        package="0402",
        nominal_f=1.5e-6,
        rated_v=35,
        dielectric="X5R",
        esr_ohm=0.006,
        esl_h=0.33e-9,
        bias_curve=[
            [0, 1],
            [2 / 35, 0.80],
            [4 / 35, 0.51],
            [5 / 35, 0.40],
            [10 / 35, 0.17],
            [16 / 35, 0.10],
            [1, 0.04],
        ],
    ),
}


def series_model(mpn, supplied, component, volts, temp):
    """Resolve the selected manufacturer's model; never inherit a prior BOM's derating."""
    if not isinstance(mpn, str) or not mpn.strip() or len(mpn) > 128:
        raise ValueError("An MLCC must have a specific MPN.")
    ota_fits = get_ota_domain("passive_models").get("vendor_fits", {})
    raw = supplied.get(mpn)
    if raw is None:
        raw = ota_fits.get(mpn.strip().upper(), TDK_FITS.get(mpn))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Missing MLCC model: {mpn}")
    spec = dict(raw)
    package = spec.pop("package", None)
    manufacturer = spec.pop("manufacturer", None)
    if not isinstance(manufacturer, str) or not manufacturer.strip():
        raise ValueError("Manufacturer required.")
    if package not in ("0201", "0402", "0603", "0805", "1206", "1210"):
        raise ValueError("Unknown EIA package.")
    if not matches_capacitor_site(component, package):
        raise ValueError("footprint_mismatch")
    required = {"rated_v", "esr_ohm", "esl_h", "nominal_f", "dielectric"}
    if not required <= spec.keys() or any(
        not isinstance(spec[k], (int, float))
        or isinstance(spec[k], bool)
        or not math.isfinite(spec[k])
        or spec[k] <= 0
        for k in required - {"dielectric"}
    ):
        raise ValueError("Specify positive nominal_f, rated_v, esr_ohm, esl_h and dielectric.")
    if spec.get("spice"):
        raise ValueError("Use a characterized series-RLC fit, not a SPICE subcircuit.")
    if str(spec["dielectric"]).upper() not in {"C0G", "NP0"} and not (
        spec.get("bias_curve") or "kappa_rated" in spec
    ):
        raise ValueError("Class-II dielectric requires a bias curve or kappa_rated.")
    for key in ("bias_curve", "temperature_curve"):
        if key in spec and spec[key]:
            points = np.asarray(spec[key], float)
            if (
                points.ndim != 2
                or points.shape[1] != 2
                or not np.isfinite(points).all()
                or (points[:, 1] <= 0).any()
                or (np.diff(points[:, 0]) <= 0).any()
            ):
                raise ValueError("Invalid MLCC derating curve.")
    try:
        model = CapacitorModelSpec.from_dict(spec)
        derating = resolve_capacitor_derating(
            component, model.nominal_f, volts, temperature_c=temp, model_spec=model
        )
    except (TypeError, AttributeError) as exc:
        raise ValueError("Invalid MLCC model.") from exc
    if (
        derating["outside_rating"]
        or not math.isfinite(derating["effective_f"])
        or derating["effective_f"] <= 0
    ):
        raise ValueError("outside_rating")
    return dict(
        refdes=component.refdes,
        component_id=component.component_id,
        action="populate" if component.dnp else "replace",
        mpn=mpn,
        manufacturer=manufacturer,
        package=package,
        model_spec=asdict(model),
        original_value=component.value,
        value=f"{model.nominal_f * 1e9:.12g}nF",
        effective_f=float(derating["effective_f"]),
        factors=derating["factors"],
        esr_ohm=model.esr_ohm,
        esl_h=model.esl_h,
        rated_v=model.rated_v,
        dielectric=model.dielectric,
        nominal_f=model.nominal_f,
        model_source="supplied" if mpn in supplied else "tdk_plot_fit",
    )


def bound_capacitors(board, ground, power, voltage, temp, intent):
    """Reserve DNP branches as exactly open circuits at their already routed pads."""
    layers = [layer.name for layer in board.copper_layers()]
    parts = {c.refdes: c for c in board.components}
    fitted = replace(board, components=[replace(c, dnp=False) for c in board.components])
    caps = auto_detect_decaps(fitted, ground, layers, intent=intent)
    models = (intent.models or {}).get("capacitors", {}) if intent else {}
    values = intent.c_at_bias if intent else {}
    result = {}
    for cap in caps:
        ref = cap.refdes
        part = parts.get(ref)
        if part and part.dnp:
            cap = replace(cap, capacitance_f=0.0)
        elif cap.power_net == power:
            spec = models.get(ref)
            derating = resolve_capacitor_derating(
                part,
                parse_capacitance_farads(cap.value_text, cap.footprint)[0],
                voltage,
                temperature_c=temp,
                model_spec=spec,
                c_at_bias=values.get(ref),
            )
            cap = replace(cap, capacitance_f=derating["effective_f"], derating=derating)
            if spec is not None:
                model = CapacitorModelSpec.from_dict(spec)
                cap = replace(cap, esr_ohm=model.esr_ohm, esl_h=model.esl_h + cap.mounting_esl_h)
        result[ref] = cap
    return result


def install_mlcc(site: DecapElement, part: dict) -> DecapElement:
    """Change the package RLC together and retain the mounting contribution exactly once."""
    return replace(
        site,
        capacitance_f=part["effective_f"],
        esr_ohm=part["esr_ohm"],
        esl_h=part["esl_h"] + site.mounting_esl_h,
        value_text=part["value"],
        derating={"effective_f": part["effective_f"], "factors": part["factors"]},
    )


def mask_points(points):
    limits = np.asarray(points, float)
    if (
        limits.ndim != 2
        or limits.shape[1] != 2
        or len(limits) < 1
        or not np.isfinite(limits).all()
        or (limits <= 0).any()
        or (np.diff(limits[:, 0]) <= 0).any()
    ):
        raise ValueError("Use ascending positive [Hz, ohm] mask points.")
    return limits


def summarize_band(frequencies, envelope, mask=None):
    """Retain actual interior resonances separately from an endpoint maximum."""
    f, z = np.asarray(frequencies, float), np.asarray(envelope, float)
    if not np.isfinite(z).all() or np.any(z < 0) or not len(z):
        raise ValueError("Non-finite or empty impedance sweep.")
    i = int(np.argmax(z))
    local = np.flatnonzero((z[1:-1] > z[:-2]) & (z[1:-1] >= z[2:])) + 1
    out = dict(
        peak_ohm=float(z[i]),
        peak_hz=float(f[i]),
        local_peaks=[
            dict(hz=float(f[j]), ohm=float(z[j])) for j in sorted(local, key=lambda j: -z[j])[:8]
        ],
    )
    if mask is not None:
        x, y = mask_points(mask).T
        if x[0] < f[0] or x[-1] > f[-1]:
            raise ValueError("The sweep must cover the mask.")
        # Explicit points cover the whole study band (constant limits outside knots).
        ratios = z / np.exp(np.interp(np.log(f), np.log(x), np.log(y)))
        worst = int(np.argmax(ratios))
        out.update(worst_ratio=float(ratios[worst]), worst_hz=float(f[worst]))
    return out


def normalize_mlcc_catalog(catalog):
    """Normalize dict or shorthand array MLCC catalogs into canonical SI spec dicts."""
    if not isinstance(catalog, (dict, list)):
        return catalog

    def _norm_spec(raw_spec):
        if not isinstance(raw_spec, Mapping):
            return raw_spec
        out = dict(raw_spec)
        out.pop("mpn", None)
        out.pop("part", None)
        if "nominal_f" not in out and out.get("c_nf") is not None:
            out["nominal_f"] = float(out.pop("c_nf")) * 1e-9
        else:
            out.pop("c_nf", None)
        if "nominal_f" not in out and out.get("capacitance_nf") is not None:
            out["nominal_f"] = float(out.pop("capacitance_nf")) * 1e-9
        else:
            out.pop("capacitance_nf", None)
        if "esr_ohm" not in out and out.get("esr_mohm") is not None:
            out["esr_ohm"] = float(out.pop("esr_mohm")) * 1e-3
        else:
            out.pop("esr_mohm", None)
        if "esl_h" not in out and out.get("esl_nh") is not None:
            out["esl_h"] = float(out.pop("esl_nh")) * 1e-9
        else:
            out.pop("esl_nh", None)
        out.setdefault("manufacturer", "Custom")
        out.setdefault("package", "0402")
        out.setdefault("rated_v", 16.0)
        out.setdefault("dielectric", "X7R")
        if (
            str(out.get("dielectric", "")).upper() not in {"C0G", "NP0"}
            and "bias_curve" not in out
            and "kappa_rated" not in out
        ):
            out["kappa_rated"] = 0.5
        return out

    if isinstance(catalog, list):
        mapped = {}
        for idx, item in enumerate(catalog, start=1):
            if not isinstance(item, Mapping):
                raise ValueError("Provide an object for each catalog item.")
            mpn = str(item.get("mpn") or item.get("part") or f"CUSTOM_MLCC_{idx}").strip()
            if not mpn:
                raise ValueError("An MLCC must have a specific MPN.")
            mapped[mpn] = _norm_spec(item)
        return mapped

    normalized = {}
    for mpn, raw_spec in catalog.items():
        if isinstance(raw_spec, Mapping) and any(
            k in raw_spec for k in ("c_nf", "capacitance_nf", "esr_mohm", "esl_nh", "part", "mpn")
        ):
            normalized[mpn] = _norm_spec(raw_spec)
        else:
            normalized[mpn] = raw_spec
    return normalized


class PdnSweep:
    """Analytic parallel load-pad estimate with source + spreading + installed series RLCs.

    Uses the pdn_ic_target spreading law. Each replacement changes an entire admittance
    curve. The source term includes effective copper loss, so current steering also
    changes the resonance damping. Returns the worst load at each sampled frequency.
    """

    def __init__(self, board: BoardGeometry, net, sources, loads, caps, options, mask):
        opts = dict(options or {})
        if "source_r_mohm" in opts:
            r_mohm = opts.pop("source_r_mohm")
            if "source_r_ohm" not in opts and r_mohm is not None:
                if type(r_mohm) not in (int, float) or not math.isfinite(r_mohm) or r_mohm < 0:
                    raise ValueError("Invalid PDN source or frequency band.")
                if r_mohm > 0:
                    opts["source_r_ohm"] = float(r_mohm) * 1.0e-3
        lo, hi = opts.get("band_hz", [1e4, 3e8])
        points = opts.get("points", 601)
        if opts.keys() - {"band_hz", "points", "source_r_ohm", "source_l_nh"}:
            raise ValueError("Unknown PDN sweep option.")
        r, source_l = opts.get("source_r_ohm", 0.01), opts.get("source_l_nh", 1.0)
        if not (
            0 < lo < hi <= 1e12
            and isinstance(points, int)
            and 3 <= points <= 8193
            and 0 < r < math.inf
            and 0 <= source_l < math.inf
        ):
            raise ValueError("Invalid PDN source or frequency band.")
        extra = mask_points(mask)[:, 0] if mask is not None else []
        if len(extra) and (extra[0] < lo or extra[-1] > hi):
            raise ValueError("PDN band must cover mask.")
        self.freq = np.unique(np.r_[np.geomspace(lo, hi, points), extra])
        self.mask = mask
        self.s = 2j * np.pi * self.freq[None, :]
        pads = board.pads_on_net(net)
        drive = [(p.x_mm, p.y_mm) for p in pads if p.refdes in sources]
        probes = [[(p.x_mm, p.y_mm) for p in pads if p.refdes == ref] for ref in loads]
        if not drive or not probes or not all(probes):
            raise ValueError("PDN needs bound source and load pads.")
        h = min((x.thickness_m for x in board.stackup if x.kind == "dielectric"), default=2e-4)

        def spread(contacts):
            return (
                2e-7
                * h
                * np.log1p(
                    np.array(
                        [min(math.dist(p, q) for p in sites for q in contacts) for sites in probes]
                    )[:, None]
                    / 0.2
                )
            )

        self.source_z = r + self.s * (source_l * 1e-9 + spread(drive))
        self.spread = {
            ref: spread([(c.x_mm, c.y_mm)]) for ref, c in caps.items() if c.power_net == net
        }
        self.base = {ref: self._branch(caps[ref]) for ref in self.spread}
        self.total = sum(self.base.values(), np.zeros_like(self.source_z))

    def _branch(self, cap):
        if cap.capacitance_f == 0:
            return 0j
        return 1 / (
            cap.esr_ohm
            + self.s * (cap.esl_h + self.spread[cap.refdes])
            + 1 / (self.s * cap.capacitance_f)
        )

    def evaluate(self, replacements, copper_r_ohm, *, curves=False):
        y = self.total + 1 / (self.source_z + copper_r_ohm)
        for ref, cap in replacements.items():
            if ref in self.base:
                y += self._branch(cap) - self.base[ref]
        z = np.max(np.abs(1 / y), axis=0)
        out = summarize_band(self.freq, z, self.mask)
        if curves:
            out.update(frequencies_hz=self.freq.tolist(), z_ohm=z.tolist())
        return out
