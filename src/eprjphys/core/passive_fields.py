"""Bounded, offline interpretation of BOM values. Missing data is not a part number."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .device_fields import device_attributes
from .ir import Component
from .ota_registry import get_ota_domain

# Stable exact keys, never infer specifications from an arbitrary distributor number.
# Sources and the limits of the package estimates are in docs/design/integrity.md.
_CATALOG = {
    # Order code: manufacturer part, F, V, ceramic, tolerance %, EIA size
    "C77020": ("GRM155R71H104KE14D", 100e-9, 50, "X7R", 10, "0402"),
    "C14445": ("CL05A105KP5NNNC", 1e-6, 10, "X5R", 10, "0402"),
    "C1547": ("0402CG120J500NT", 12e-12, 50, "C0G", 5, "0402"),
    "C1525": ("CL05B104KO5NNNC", 100e-9, 16, "X7R", 10, "0402"),
    "C14663": ("CC0603KRX7R9BB104", 100e-9, 50, "X7R", 10, "0603"),
    "C19702": ("CL10A106KP8NNNC", 10e-6, 10, "X5R", 10, "0603"),
    "C15850": ("CL21A106KAYNNNE", 10e-6, 25, "X5R", 10, "0805"),
}
# Body ESL (nH), series loss (ohms), full-bias loss coefficient. No mounting L.
_PACKAGE = {
    "0201": (0.25, 0.035, 0.88),
    "0402": (0.4, 0.025, 0.80),
    "0603": (0.55, 0.020, 0.70),
    "0805": (0.75, 0.015, 0.58),
    "1206": (1.0, 0.012, 0.48),
    "1210": (1.15, 0.010, 0.40),
    "1812": (1.4, 0.010, 0.35),
}
_METRIC = dict(zip(("0603", "1005", "1608", "2012", "3216", "3225", "4532"), _PACKAGE, strict=True))
_SCALE = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "R": 1, "": 1}
_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_TOL = {"F": 1, "G": 2, "J": 5, "K": 10, "M": 20}
_MATERIAL = re.compile(
    r"C[0O]G|NP[0O]|X[57]R|X6S|Y5V|polymer|tantal|electrolytic|聚合物|钽|电解", re.I
)


def _normalized(s):
    return str(s).strip().replace("µ", "u").replace("μ", "u").replace("Ω", "Ω").replace("％", "%")


def _scale(prefix):
    return _SCALE.get(prefix, _SCALE.get(prefix.lower(), 1))


def quantity(text, unit, *, bare=False):
    """Read a signed engineering quantity with the requested unit, not a package/model digit."""
    s = _normalized(text)
    if bare and re.fullmatch(r"[+-]?" + _NUMBER, s):
        v = float(s)
    elif m := re.search(
        rf"(?<![a-zA-Z0-9.+-])([+-]?{_NUMBER})\s*([pPnNuUmkKM]?)\s*"
        rf"(?:{unit})(?![a-zA-Z0-9])",
        s,
        re.I,
    ):
        v = float(m[1]) * _scale(m[2])
    else:
        return None
    return v if math.isfinite(v) else None


def resistance(text):
    s = _normalized(text)
    v = quantity(s, "Ω|ohms?|欧姆|欧|R", bare=True)
    if v is None and (m := re.fullmatch(r"(\d*)\s*([rRkKmM])(\d*)\s*(?:Ω|[Oo]hm)?", s)):
        if not (m[1] or m[3]):
            return None
        v = float(f"{m[1] or 0}.{m[3] or 0}") * _scale("R" if m[2] == "r" else m[2])
    return v if v is not None and 0 <= v <= 1e10 else None


def reactive(text, *, inductor=False):
    """SI or RKM, e.g. 4.7 µF, 4u7, 2R2 uH (inductors), 104K (capacitors)."""
    s = _normalized(text)
    unit = "H" if inductor else "F"
    v = quantity(s, unit)
    if v is None and (
        m := re.fullmatch(rf"(\d*(?:\.\d+)?)\s*([pPnNuUmR])(\d*)\s*{unit}?", s, re.I)
    ):
        if (not m[1] and not m[3]) or ("." in m[1] and m[3]):
            return None
        prefix = m[2].lower()
        if prefix == "r":
            prefix = "u" if inductor else "p"
        v = float((m[1] or "0") + ("." + m[3] if m[3] else "")) * _scale(prefix)
    if v is None and inductor and (m := re.fullmatch(r"(\d+)[Rr](\d+)\s*u[Hh]", s)):
        v = float(m[1] + "." + m[2]) * 1e-6
    if not inductor and v is None and (m := re.fullmatch(r"(\d\d)([0-8])[FfGgJjKkMm]?", s)):
        v = int(m[1]) * 10 ** int(m[2]) * 1e-12
    if v is None and re.fullmatch(_NUMBER, s) and float(s) < 1:
        v = float(s)
    return v if v is not None and 1e-14 <= v <= 1 else None


def _effective_catalog() -> dict[str, tuple[str, float, float, str, float, str]]:
    ota_cat = get_ota_domain("passive_models").get("mlcc_catalog")
    if not ota_cat:
        return _CATALOG
    merged = dict(_CATALOG)
    for key, spec in ota_cat.items():
        merged[key] = (
            spec["mpn"],
            spec["nominal_f"],
            spec["rated_v"],
            spec["dielectric"],
            spec["tolerance_pct"],
            spec["package"],
        )
    return merged


def _effective_package() -> dict[str, tuple[float, float, float]]:
    ota_pkg = get_ota_domain("passive_models").get("package_rl")
    if not ota_pkg:
        return _PACKAGE
    merged = dict(_PACKAGE)
    for size, spec in ota_pkg.items():
        merged[size] = (spec["esl_nh"], spec["esr_ohm"], spec["bias_depth"])
    return merged


def _size(text):
    pkg = _effective_package()
    # 0603_1608Metric is imperial 0603; a lone 0603Metric is imperial 0201.
    for m in re.finditer(r"(?<!\d)(\d{4})(?!\d)(\s*(?:metric|公制))?", text, re.I):
        if m[2] and m[1] in _METRIC:
            return _METRIC[m[1]]
        if m[1] in pkg:
            return m[1]
        if m[1] in _METRIC:
            return _METRIC[m[1]]
    dims = re.search(
        r"(?<![0-9.])L?(\d(?:\.\d)?)\s*(?:mm)?\s*[-x×*]\s*W?(\d(?:\.\d)?)(?![\d.])", text, re.I
    )
    if dims:
        key = "".join(f"{round(float(v) * 10):02d}" for v in dims.groups())
        return _METRIC.get(key)
    return None


def _tol(text):
    t = _normalized(text).upper()
    if t in _TOL:
        return _TOL[t]
    # For asymmetric errors the existing model is a lower-bound capacitance model.
    m = re.search(r"[-−](\d+(?:\.\d+)?)\s*%", t) or re.search(r"(\d+(?:\.\d+)?)\s*%", t)
    if m and float(m[1]) < 100:
        return float(m[1])
    if re.fullmatch(_NUMBER, t):
        x = float(t)
        if 0 <= x < 100:
            return x * 100 if x < 1 else x
    return None


def _coded_part(text):
    """Decode only recognized ceramic part families, not a free-standing numeric substring."""
    catalog = _effective_catalog()
    for key, row in catalog.items():
        if text == row[0] or text == key:
            return row[1:]
    if m := re.fullmatch(
        r"GRM(03|15|18|21|31|32)\w(5C|R6|R7)(0J|1A|1C|1E|1H|2A)(\d{3})([FGJKM])\w*", text
    ):
        pkg = {"03": "0201", "15": "0402", "18": "0603", "21": "0805", "31": "1206", "32": "1210"}[
            m[1]
        ]
        material = {"5C": "C0G", "R6": "X5R", "R7": "X7R"}[m[2]]
        rating = {"0J": 6.3, "1A": 10, "1C": 16, "1E": 25, "1H": 50, "2A": 100}[m[3]]
        return reactive(m[4]), rating, material, _TOL[m[5]], pkg
    if m := re.fullmatch(r"CL(03|05|10|21|31|32)(A|B|C)(\d{3})([FGJKM])([QPOABC])\w*", text):
        pkg = {"03": "0201", "05": "0402", "10": "0603", "21": "0805", "31": "1206", "32": "1210"}[
            m[1]
        ]
        material = {"A": "X5R", "B": "X7R", "C": "C0G"}[m[2]]
        rating = {"Q": 6.3, "P": 10, "O": 16, "A": 25, "B": 50, "C": 100}[m[5]]
        return reactive(m[3]), rating, material, _TOL[m[4]], pkg
    return (None,) * 5


@dataclass(frozen=True)
class CapFields:
    nominal: float | None
    rated: float | None
    dielectric: str
    tolerance_pct: float | None
    package: str
    esr: float | None
    esl: float | None
    evidence: str

    def model(self, bias_v=0):
        ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
        allowed_diels = {"unknown", "C0G", "X5R", "X7R", "X6S", "Y5V", *ota_diels.keys()}
        if not self.nominal or self.dielectric not in allowed_diels:
            return None
        kind = self.dielectric
        if kind == "unknown":
            # Do not mislabel a bulk capacitor as a ceramic.
            if self.package == "unknown" or self.nominal > 100e-6:
                return None
            kind = "C0G" if self.nominal <= 1e-9 else "X7R"
        pkg_map = _effective_package()
        esl, esr, _ = pkg_map.get(self.package, (0.8, 0.025, 0.70))
        if self.nominal <= 10e-9:
            esr = max(0.04, esr)
        spec = dict(
            nominal_f=self.nominal,
            dielectric=kind,
            esl_h=self.esl if self.esl is not None else esl * 1e-9,
            esr_ohm=self.esr if self.esr is not None else esr,
        )
        if self.tolerance_pct is not None:
            spec["tolerance"] = f"{self.tolerance_pct:g}%"
        if self.rated:
            spec["rated_v"] = self.rated
        if kind != "C0G":
            spec["rated_v"] = self.rated or assumed_rating(bias_v)
            spec["bias_curve"] = [
                [x, bias_factor(kind, self.package, x)] for x in (0.0, 0.25, 0.50, 0.75, 1.0)
            ]
        return spec


def assumed_rating(bias):
    target = abs(bias) * 1.8
    return next((x for x in (2.5, 4, 6.3, 10, 16, 25, 50, 100) if x >= target), target)


def bias_factor(kind, size, fraction):
    pkg_map = _effective_package()
    depth = pkg_map.get(size, (0, 0, 0.7))[2]
    scales = {"X5R": 1.05, "X7R": 0.9, "X6S": 1.1, "Y5V": 1.3}
    ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
    for dk, spec in ota_diels.items():
        scales[dk] = spec.get("bias_scale", 1.0)
    scale = scales.get(kind, 0.0)
    return 1 - min(0.95, depth * scale * min(abs(fraction), 1) ** 1.25)


def capacitor_fields(comp: Component) -> CapFields:
    """Only consume selected electronics fields. Never search paths, UUIDs or arbitrary notes."""
    source = {**comp.attributes, **device_attributes(comp.attributes)}
    attrs = {re.sub(r"[ _-]", "", k).lower(): _normalized(v) for k, v in source.items()}

    def get(*keys):
        return next((attrs[k] for k in keys if attrs.get(k)), "")

    primary = get("capacitance", "容值", "电容量") or _normalized(comp.value) or get("value")
    product = " ".join(
        (
            get("partname", "productname", "lcscpartname", "商品名称", "商品名"),
            get("description", "描述"),
            _normalized(comp.part_class),
        )
    )
    mpn = get("model", "manufacturerpart", "manufacturerpartnumber", "mpn", "型号", "title").upper()
    supplier = get(
        "supplierpart", "lcsc", "lcscpart", "lcscpartnumber", "lcscid", "商品编号", "立创编号"
    )
    supplier = re.sub(r"^(?:LCSC\s*[:#]?\s*)", "", supplier.upper())
    coded = _coded_part(mpn) if mpn else _coded_part(primary.upper())
    evidence = "mpn" if coded[0] else ""
    if not coded[0] and supplier in _effective_catalog():
        coded = _coded_part(supplier)
        evidence = "lcsc"
    nominal = reactive(primary) or reactive(product)
    # A tolerance letter disambiguates an EIA value token from a package dimension.
    code = re.search(r"(?<![0-9a-z])(\d{3})([FGJKM])(?![0-9a-z])", primary + " " + product, re.I)
    if not nominal and code:
        nominal = reactive(code[1])
    if nominal and coded[0] and not math.isclose(nominal, coded[0], rel_tol=1e-6):
        coded = (None,) * 5
        evidence = "conflicting_part_ignored"
    nominal = nominal or coded[0]
    explicit = get("ratedvoltage", "ratedvoltagev", "voltagerating", "voltage", "额定电压", "耐压")
    rated = quantity(explicit, "V(?:DC)?", bare=True)
    text = " ".join((primary, product))
    if not rated:
        matched = re.search(
            r"(?:额定电压|耐压|rated voltage)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*V", text, re.I
        )
        rated = float(matched[1]) if matched else quantity(text, "V(?:DC)?")
        if not rated and (m := re.search(r"(?<![0-9a-z])(\d{1,2})V(\d)(?![0-9a-z])", text, re.I)):
            rated = float(m[1] + "." + m[2])
        rated = rated or coded[1]
    if rated is not None and not 0 < rated <= 10000:
        rated = None
    material = _MATERIAL.search(
        " ".join((get("dielectric", "temperaturecoefficient", "介质", "温度系数"), text, mpn))
    )
    kind = material[0].upper() if material else coded[2] or "unknown"
    if kind in {"NPO", "NP0", "COG"}:
        kind = "C0G"
    package = (
        next(
            (
                size
                for t in (
                    get("package", "supplierfootprint", "封装"),
                    comp.footprint_name,
                    comp.footprint,
                    text,
                )
                if (size := _size(t))
            ),
            None,
        )
        or coded[4]
        or "unknown"
    )
    tol = _tol(get("tolerance", "容差", "精度", "误差"))
    if tol is None:
        tol = _tol(text) if "%" in text else None
    if tol is None and nominal:
        absolute = get("tolerance", "容差", "精度", "误差")
        if not absolute and (m := re.search(r"±\s*(\d+(?:\.\d+)?\s*[pnu]F)", text, re.I)):
            absolute = m[1]
        delta = quantity(absolute.lstrip("±"), "F")
        if delta and 0 < delta < nominal:
            tol = 100 * delta / nominal
    if tol is None:
        tol = _TOL[code[2].upper()] if code else coded[3]
    esr = resistance(get("esr", "esrohm", "等效串联电阻"))
    esl = quantity(get("esl", "eslh", "等效串联电感"), "H", bare=True)
    if not esl or esl < 0:
        esl = None
    return CapFields(nominal, rated, kind, tol, package, esr, esl, evidence or "fields")
