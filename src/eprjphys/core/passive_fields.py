"""Bounded, offline interpretation of BOM values. Missing data is not a part number."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .component_catalog import lookup_passive_spec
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

# Single-source-of-truth component BODY parasitics: package -> (body_esl_nh, esr_mohm).
# IMPORTANT: ESL values represent component BODY inductance ONLY (no PCB pad/trace/via
# mounting inductance). Callers such as ``gnd_return.py`` add ``mounting_esl_h`` separately
# on top of these values so mounting inductance is never double-counted.
PACKAGE_CAP_RL: dict[str, tuple[float, float]] = {
    # Standard imperial MLCC body parasitics (EIA 0201 .. 2220)
    "0201": (0.25, 35.0),
    "0402": (0.40, 25.0),
    "0603": (0.55, 20.0),
    "0805": (0.75, 15.0),
    "1206": (1.00, 12.0),
    "1210": (1.15, 10.0),
    "1812": (1.40, 10.0),
    "2220": (1.65, 8.0),
    # Molded SMD tantalum cases (EIA 3216-18 .. 7343-43; AVX TAJ / KEMET T491 typical @ 100 kHz)
    "CASE-A": (1.80, 2500.0),
    "CASE-B": (2.20, 1200.0),
    "CASE-C": (2.50, 600.0),
    "CASE-D": (2.80, 400.0),
    "CASE-E": (3.00, 300.0),
    # Conductive polymer SMD cases (low-ESR solid polymer typical @ 100 kHz)
    "POLYMER-B": (1.80, 70.0),
    "POLYMER-D": (2.20, 40.0),
    # SMD V-chip aluminum electrolytic cans (typical @ 100 kHz)
    "SMD-D4.0": (2.50, 1800.0),
    "SMD-D5.0": (3.00, 1200.0),
    "SMD-D6.3": (3.50, 600.0),
    "SMD-D8.0": (4.00, 300.0),
    "SMD-D10.0": (4.50, 200.0),
    # Through-hole radial aluminum electrolytic cans (body + lead ESL, typical @ 100 kHz)
    "CAP-TH": (6.00, 350.0),
    "RADIAL": (6.00, 350.0),
    "RADIAL-D5.0": (5.00, 600.0),
    "RADIAL-D6.3": (5.50, 400.0),
    "RADIAL-D8.0": (6.50, 250.0),
    "RADIAL-D10.0": (7.50, 180.0),
}

# Dielectrics with zero Class-II ceramic DC-bias capacitance collapse (bias factor = 1.0).
NON_MLCC_DIELECTRICS: frozenset[str] = frozenset(
    {"AL_ELEC", "TANTALUM", "POLYMER", "C0G", "NP0", "FILM"}
)
_BULK_DIELECTRICS: frozenset[str] = frozenset({"AL_ELEC", "TANTALUM", "POLYMER", "FILM"})

_MLCC_BIAS_DEPTH: dict[str, float] = {
    "0201": 0.88,
    "0402": 0.80,
    "0603": 0.70,
    "0805": 0.58,
    "1206": 0.48,
    "1210": 0.40,
    "1812": 0.35,
    "2220": 0.30,
}

# Body ESL (nH), series loss (ohms), full-bias loss coefficient. No mounting L.
_PACKAGE: dict[str, tuple[float, float, float]] = {
    pkg: (PACKAGE_CAP_RL[pkg][0], PACKAGE_CAP_RL[pkg][1] * 1e-3, depth)
    for pkg, depth in _MLCC_BIAS_DEPTH.items()
}
_METRIC = dict(
    zip(
        ("0603", "1005", "1608", "2012", "3216", "3225", "4532", "5750"),
        ("0201", "0402", "0603", "0805", "1206", "1210", "1812", "2220"),
        strict=True,
    )
)
_SCALE = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
    "g": 1e9,
    "R": 1,
    "": 1,
}
_RESISTOR_TRAIL_RE = re.compile(
    r"(?:[\s,/_]+(?:"
    r"(?:±|\+/-)?\s*\d+(?:\.\d+)?\s*%"
    r"|\d+\s*/\s*\d+\s*[wW]"
    r"|\d+(?:\.\d+)?\s*[mM]?[wW]"
    r"|\d+\s*ppm(?:/[°cCkK]+)?"
    r"|[rRcC]?(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)"
    r"))+$"
)
_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_TOL = {"B": 1, "C": 1, "D": 1, "F": 1, "G": 2, "J": 5, "K": 10, "M": 20, "Z": 20}
_MATERIAL = re.compile(
    r"C[0O]G|NP[0O]|X[57]R|X6S|Y5V|AL[_-]?ELEC|TANTAL(?:UM)?|POLYMER|ELECTROLYTIC|"
    r"FILM|SOLID[_-]?POLYMER|POSCAP|OS-?CON|CBB|MKP|MKS\d?|FKP\d?|WIMA|"
    r"NICHICON|ELNA|RUBYCON|SILMIC|聚合物|固态|钽|铝电解|电解|薄膜|聚丙烯|涤纶|云母",
    re.I,
)

# Bulk capacitor footprint patterns (EasyEDA/JLC, KiCad, and IPC conventions).
_CASE_LETTER_RE = re.compile(
    r"(?<![A-Z0-9])(?:CASE|TANT|EIA|SMC)[-_ ]?([ABCDE])(?:$|[^A-Z0-9])",
    re.I,
)
_CAP_TH_DIAM_RE = re.compile(
    r"(?:CAP[-_ ]?TH|RADIAL|CP[-_ ]?RADIAL|EL[-_ ]?TH).*?(?:BD|D)(\d+(?:\.\d+)?)",
    re.I,
)
_CAP_DIAM_SHORT_RE = re.compile(r"(?<![A-Z0-9])CAP[-_ ]?D(\d+(?:\.\d+)?)(?![\d.])", re.I)
_CAP_SMD_CAN_RE = re.compile(
    r"(?:CAP[-_ ]?SMD|SMD[-_ ]?D|CM\s*D|V[-_ ]?CHIP|AL[-_ ]?SMD).*?"
    r"(?:BD|D\(?|[-_])(\d+(?:\.\d+)?)(?:\s*[*xX×]\s*(\d+(?:\.\d+)?))?",
    re.I,
)
_CAN_DIM_STAR_RE = re.compile(
    r"(?<![0-9.])(\d+(?:\.\d+)?)\s*\*\s*(\d+(?:\.\d+)?)(?![0-9.])",
)
_CAP_TH_GENERIC_RE = re.compile(r"(?<![A-Z0-9])(?:CAP[-_ ]?TH|RADIAL|CP[-_ ]?RADIAL)", re.I)
_MOLDED_TANT_DIM_MAP: dict[tuple[str, str], str] = {
    ("3.2", "1.6"): "CASE-A",
    ("3.5", "2.8"): "CASE-B",
    ("6.0", "3.2"): "CASE-C",
    ("7.3", "4.3"): "CASE-D",
}
_TANT_EIA_CODE_MAP: dict[str, str] = {
    "3216": "CASE-A",
    "3528": "CASE-B",
    "6032": "CASE-C",
    "7343": "CASE-D",
}

# Ferrite bead & power inductor MPN helpers
_BEAD_Z_TEXT_RE = re.compile(
    r"(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*(?:Ω|ohm|R)\s*@\s*100\s*MHz",
    re.I,
)
_BEAD_MPN_RE = re.compile(
    r"\b(?:BLM(03|15|18|21|31)[A-Z]{2}|MPZ(1005|1608|2012)[A-Z]|"
    r"(?:GZ|UPZ|CBW)(1005|1608|2012|201209)[A-Z])(\d{2})(\d)\w*",
    re.I,
)
_IND_MPN_VALUE_RE = re.compile(
    r"\b(?:DFE|SWPA|FXL|FNR|CDRH|NR|XAL|XFL|VLS|SPM|IHLP)\w*[-_S](\d+R\d+|\d{3})[A-Z]?\b",
    re.I,
)


_SMD_PKG_ZERO_RE = re.compile(r"^0\d{3}$")
_RES_SEARCH_RKM_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+)([rRkKmM])(\d+)(?![A-Za-z0-9%])")
_RES_SEARCH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*"
    r"(?:([mM][eE][gG]|[kKmMgG]?)\s*(?:Ω|ω|[Oo]hms?|OHMS?|欧姆|欧)"
    r"|([mM][eE][gG]|[rRkKmMgG]))(?![A-Za-z0-9])"
)


def _normalized(s):
    return str(s).strip().replace("µ", "u").replace("μ", "u").replace("Ω", "Ω").replace("％", "%")


def _scale(prefix: str) -> float:
    if prefix and prefix.lower() == "meg":
        return 1e6
    return _SCALE.get(prefix, _SCALE.get(prefix.lower(), 1))


def _parse_rkm(whole: str, prefix: str, frac: str, *, milli_m: bool = False) -> float | None:
    """Convert an RKM/IEC shorthand triple (e.g. ``('4', 'k', '7')``) to a float."""
    if not (whole or frac):
        return None
    pfx = "R" if prefix == "r" else ("m" if (milli_m and prefix == "M") else prefix)
    v = float(f"{whole or 0}.{frac or 0}") * _scale(pfx)
    return v if math.isfinite(v) else None


def _scale_with_unit(prefix: str, matched_unit: str) -> float:
    if prefix == "M":
        u = matched_unit.strip()
        u_up = u.upper()
        # In PCB BOMs/attributes, MA/MV/MF/MH/MW/MR and all-caps MOHM/MOHMS are milli (1e-3),
        # whereas MHz and mixed-case MΩ/Mohm remain Mega (1e6).
        if u_up in {"A", "V", "VDC", "F", "H", "W", "R"} or (
            u_up in {"OHM", "OHMS"} and u.isupper()
        ):
            return 1e-3
    return _scale(prefix)


def quantity(text, unit, *, bare=False):
    """Read a signed engineering quantity with the requested unit, not a package/model digit."""
    s = _normalized(text)
    if bare and re.fullmatch(r"[+-]?" + _NUMBER, s):
        v = float(s)
    elif m := re.search(
        rf"(?<![a-zA-Z0-9.+-])([+-]?{_NUMBER})\s*((?:meg|[pPnNuUmkKM])?)\s*"
        rf"({unit})(?![a-zA-Z0-9])",
        s,
        re.I,
    ):
        v = float(m[1]) * _scale_with_unit(m[2], m[3])
    else:
        return None
    return v if math.isfinite(v) else None


def resistance(
    text,
    *,
    milli_m: bool = False,
    search: bool = False,
    allow_bare: bool = True,
    reject_smd_package_code: bool = False,
):
    if text is None:
        return None
    s = _normalized(text)
    if not s:
        return None
    head = _RESISTOR_TRAIL_RE.sub("", s).strip()
    if not head:
        return None
    smd_pkg_blocked = reject_smd_package_code and bool(_SMD_PKG_ZERO_RE.fullmatch(head))
    v = quantity(head, "Ω|ω|ohms?|欧姆|欧|R", bare=allow_bare and not smd_pkg_blocked)
    if v is not None and milli_m and re.search(r"\d\s*M\s*(?:Ω|ω|ohm|欧)", head):
        # Parasitic ESR/DCR cannot physically be Megaohms; uppercase MΩ/Mohm in ESR/DCR is mΩ.
        v *= 1.0e-9
    if v is None and search:
        if m := _RES_SEARCH_RKM_RE.search(head):
            v = _parse_rkm(m[1], m[2], m[3], milli_m=milli_m)
        elif m := _RES_SEARCH_UNIT_RE.search(head):
            raw_pfx = m[2] or m[3] or ""
            pfx = (
                "R"
                if raw_pfx == "r"
                else ("m" if (milli_m and raw_pfx == "M") else raw_pfx)
            )
            v = float(m[1]) * _scale(pfx)
    if v is None and (
        m := re.fullmatch(
            r"([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*([mM][eE][gG]|[rRkKmMgG])\s*"
            r"(?:Ω|ω|[Oo]hms?|OHMS?|欧姆|欧)?",
            head,
        )
    ):
        pfx = "R" if m[2] == "r" else ("m" if (milli_m and m[2] == "M") else m[2])
        v = float(m[1]) * _scale(pfx)
    if v is None and (
        m := re.fullmatch(r"(\d*)\s*([rRkKmM])(\d*)\s*(?:Ω|ω|[Oo]hms?|OHMS?|欧姆|欧)?", head)
    ):
        v = _parse_rkm(m[1], m[2], m[3], milli_m=milli_m)
    return v if v is not None and 0 <= v <= 1e10 else None


def reactive(text, *, inductor=False):
    """SI or RKM, e.g. 4.7 µF, 4u7, 2R2 uH (inductors), 104K/104M (capacitors)."""
    s = _normalized(text)
    unit = "H" if inductor else "F"
    v = quantity(s, unit)
    # Uppercase M is EIA tolerance; lowercase m without F is the SI milli prefix.
    if not inductor and v is None and (m := re.fullmatch(r"([1-9]\d)([0-8])[FfGgJjKkMZz]?", s)):
        v = int(m[1]) * 10 ** int(m[2]) * 1e-12
    if v is None and (
        m := re.fullmatch(rf"(\d*(?:\.\d+)?)\s*([pPnNuUmrR])(\d*)\s*[{unit.lower()}{unit}]?", s)
    ):
        if (not m[1] and not m[3]) or ("." in m[1] and m[3]):
            return None
        prefix = m[2].lower()
        if prefix == "r":
            prefix = "u" if inductor else "p"
        v = float((m[1] or "0") + ("." + m[3] if m[3] else "")) * _scale(prefix)
    if v is None and inductor and (
        m := re.fullmatch(r"(\d+)[Rr](\d+)(?:[FfGgJjKkMm]|\s*u[Hh])?", s)
    ):
        v = float(m[1] + "." + m[2]) * 1e-6
    if not inductor and v is None and (m := re.fullmatch(r"(\d\d)([0-8])[FfGgJjKkMmZz]?", s)):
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


def package_cap_rl(package: str) -> tuple[float, float]:
    """Return ``(body_esl_nh, esr_mohm)`` for any MLCC or bulk capacitor package key.

    Respects OTA ``package_rl`` overlays when configured. Component body ESL only
    (does not include PCB pad/via mounting inductance).
    """
    key = str(package or "").strip().upper()
    ota_pkg = get_ota_domain("passive_models").get("package_rl") or {}
    if key in ota_pkg:
        spec = ota_pkg[key]
        return float(spec["esl_nh"]), float(spec["esr_ohm"]) * 1e3
    if key in PACKAGE_CAP_RL:
        return PACKAGE_CAP_RL[key]
    return (0.80, 25.0)


def _snap_can_diameter(diam_mm: float, *, smd: bool) -> str:
    if smd:
        if diam_mm <= 4.5:
            return "SMD-D4.0"
        if diam_mm <= 5.6:
            return "SMD-D5.0"
        if diam_mm <= 7.2:
            return "SMD-D6.3"
        if diam_mm <= 9.0:
            return "SMD-D8.0"
        return "SMD-D10.0"
    if diam_mm <= 5.6:
        return "RADIAL-D5.0"
    if diam_mm <= 7.2:
        return "RADIAL-D6.3"
    if diam_mm <= 9.0:
        return "RADIAL-D8.0"
    return "RADIAL-D10.0"


def _normalize_dielectric_token(raw: str) -> str:
    tok = raw.strip().upper().replace("-", "_")
    if tok in {"NPO", "NP0", "COG", "C0G"}:
        return "C0G"
    if tok in {"X5R", "X7R", "X6S", "Y5V"}:
        return tok
    if any(k in tok for k in ("POLYMER", "SOLID", "POSCAP", "OSCON", "OS_CON", "聚合物", "固态")):
        return "POLYMER"
    if any(k in tok for k in ("TANT", "钽")):
        return "TANTALUM"
    if any(
        k in tok
        for k in ("ELEC", "AL_ELEC", "NICHICON", "ELNA", "RUBYCON", "SILMIC", "铝电解", "电解")
    ):
        return "AL_ELEC"
    if any(
        k in tok
        for k in ("FILM", "CBB", "MKP", "MKS", "FKP", "WIMA", "薄膜", "聚丙烯", "涤纶", "云母")
    ):
        return "FILM"
    return tok or "unknown"


def _bulk_package_from_text(text: str) -> str | None:
    if not text:
        return None
    s = str(text)
    if m := _CASE_LETTER_RE.search(s):
        return f"CASE-{m[1].upper()}"
    if m := _CAP_TH_DIAM_RE.search(s):
        return _snap_can_diameter(float(m[1]), smd=False)
    if m := _CAP_DIAM_SHORT_RE.search(s):
        return _snap_can_diameter(float(m[1]), smd=False)
    if m := _CAP_SMD_CAN_RE.search(s):
        diam = float(m[1])
        if 3.0 <= diam <= 20.0:
            return _snap_can_diameter(diam, smd=True)
    # Bare aluminum can syntax e.g. "6.3*5.4", "8*10.5", "10*10.5"
    if m := _CAN_DIM_STAR_RE.search(s):
        diam, height = float(m[1]), float(m[2])
        if 3.5 <= diam <= 18.0 and 3.5 <= height <= 25.0:
            return _snap_can_diameter(diam, smd=True)
    # Molded tantalum LxW footprint dimensions (e.g. CAP-SMD_L3.5-W2.8-FD -> CASE-B)
    if m := re.search(
        r"(?<![0-9.])L(\d+(?:\.\d+)?)\s*[-x×*]\s*W(\d+(?:\.\d+)?)(?![\d.])", s, re.I
    ):
        pair = (f"{float(m[1]):.1f}", f"{float(m[2]):.1f}")
        if pair in _MOLDED_TANT_DIM_MAP:
            return _MOLDED_TANT_DIM_MAP[pair]
    if _CAP_TH_GENERIC_RE.search(s):
        return "CAP-TH"
    return None


_PACKAGE_CODE = re.compile(r"(?<!\d)(\d{4})(?!\d)(\s*(?:metric|公制))?", re.I)


def package_size(text):
    """Infer standardized passive/MLCC/bulk package code from footprint or text."""
    pkg = _effective_package()
    # Check explicit bulk/tantalum/electrolytic packages BEFORE 4-digit EIA scan so
    # e.g. "CASE-B_3528" or "CAP-SMD_L3.5-W2.8-FD" is not misread as an MLCC.
    if bulk := _bulk_package_from_text(text):
        return bulk
    # 0603_1608Metric is imperial 0603; a lone 0603Metric is imperial 0201.
    for m in _PACKAGE_CODE.finditer(text):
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
        if key in _METRIC:
            return _METRIC[key]
        if key in _TANT_EIA_CODE_MAP:
            return _TANT_EIA_CODE_MAP[key]
    return None


_size = package_size


def matches_capacitor_site(comp: Component, package: str | None) -> bool:
    """Check a population ECO without assigning electrical properties to a DNP site."""
    if not isinstance(package, str) or not package or package == "unknown":
        return False
    if not comp.dnp:
        return capacitor_fields(comp).package == package

    # A reserved site has no installed part. Neither a proposed MPN nor a stale
    # BOM description establishes its land pattern. Require unambiguous site data.
    fields = [comp.footprint_name, comp.footprint]
    for attrs in (comp.attributes, device_attributes(comp.attributes)):
        fields.extend(
            value
            for key, value in attrs.items()
            if re.sub(r"[ _-]", "", key).lower() in {"package", "supplierfootprint", "封装"}
        )
    sizes = set()
    for field in fields:
        text = _normalized(field)
        if size := _size(text):
            sizes.add(size)
        # A dual-size land pattern such as C0402/C0603 is ambiguous.
        for code in _PACKAGE_CODE.finditer(text):
            if size := _size(code[0]):
                sizes.add(size)
    return sizes == {package}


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


def _decode_fenghua_voltage(code: str) -> float | None:
    c = code.upper()
    if "R" in c:
        try:
            return float(c.replace("R", "."))
        except ValueError:
            return None
    if len(c) == 3 and c.isdigit():
        return float(int(c[:2]) * (10 ** int(c[2])))
    return None


def _decode_uf_code_f(code: str) -> float | None:
    """Decode 3-character microfarad code (e.g. 101 -> 100uF, 470 -> 47uF, 4R7 -> 4.7uF)."""
    c = code.upper()
    if "R" in c:
        try:
            v = float(c.replace("R", ".")) * 1e-6
        except ValueError:
            return None
        return v if 1e-12 <= v <= 1.0 else None
    if len(c) == 3 and c.isdigit():
        v = float(int(c[:2]) * (10 ** int(c[2]))) * 1e-6
        return v if 1e-12 <= v <= 1.0 else None
    return None


def _coded_part(text):
    """Decode recognized ceramic, tantalum, electrolytic and polymer part families."""
    t = str(text or "").strip().upper()
    if not t:
        return (None,) * 5
    catalog = _effective_catalog()
    for key, row in catalog.items():
        if t == row[0].upper() or t == key.upper():
            return row[1:]

    # 1. Murata GRM* (e.g. GRM155R71H104KE14D, GRM155R6YA225KE11D, GRM21BR61H106KE43L)
    if m := re.fullmatch(
        r"GRM(03|15|18|21|31|32|43|55)\w(5C|R6|R7|C8|F5)"
        r"(0E|0G|0J|1A|1C|1E|1V|YA|1H|1J|1K|2A|2D|2E|2H|2J|3A)(\d{3})([CDFGJKMZ])[\w#-]*",
        t,
    ):
        pkg = {
            "03": "0201",
            "15": "0402",
            "18": "0603",
            "21": "0805",
            "31": "1206",
            "32": "1210",
            "43": "1812",
            "55": "2220",
        }[m[1]]
        material = {"5C": "C0G", "R6": "X5R", "R7": "X7R", "C8": "X6S", "F5": "Y5V"}[m[2]]
        rating = {
            "0E": 2.5,
            "0G": 4.0,
            "0J": 6.3,
            "1A": 10.0,
            "1C": 16.0,
            "1E": 25.0,
            "1V": 35.0,
            "YA": 35.0,
            "1H": 50.0,
            "1J": 63.0,
            "1K": 80.0,
            "2A": 100.0,
            "2D": 200.0,
            "2E": 250.0,
            "2H": 500.0,
            "2J": 630.0,
            "3A": 1000.0,
        }[m[3]]
        return reactive(m[4]), rating, material, _TOL[m[5]], pkg

    # 2. Samsung CL* (e.g. CL05B104KB54PNC, CL10A226MQ8NRNC, CL21A106KAYNNNE)
    if m := re.fullmatch(
        r"CL(03|05|10|21|31|32|43|55)(A|B|C|X|F)(\d{3})([CDFGJKMZ])([RQPOALBCDE])\w*",
        t,
    ):
        pkg = {
            "03": "0201",
            "05": "0402",
            "10": "0603",
            "21": "0805",
            "31": "1206",
            "32": "1210",
            "43": "1812",
            "55": "2220",
        }[m[1]]
        material = {"A": "X5R", "B": "X7R", "C": "C0G", "X": "X6S", "F": "Y5V"}[m[2]]
        rating = {
            "R": 4.0,
            "Q": 6.3,
            "P": 10.0,
            "O": 16.0,
            "A": 25.0,
            "L": 35.0,
            "B": 50.0,
            "C": 100.0,
            "D": 200.0,
            "E": 250.0,
        }[m[5]]
        return reactive(m[3]), rating, material, _TOL[m[4]], pkg

    # 3. Yageo CC* (e.g. CC0603KRX7R9BB104, CC0805KKX7R9BB105, CC0402JRNPO9BN101)
    if m := re.fullmatch(
        r"CC(0201|0402|0603|0805|1206|1210|1812|2220)([BCDFGJKMZ])[RKMN]"
        r"(NPO|C0G|X5R|X7R|X6S|Y5V)([4567890AB])[A-Z0-9]{2}(\d{3})\w*",
        t,
    ):
        material = "C0G" if m[3] == "NPO" else m[3]
        rating = {
            "4": 4.0,
            "5": 6.3,
            "6": 10.0,
            "7": 16.0,
            "8": 25.0,
            "9": 50.0,
            "0": 100.0,
            "A": 200.0,
            "B": 500.0,
        }[m[4]]
        return reactive(m[5]), rating, material, _TOL[m[2]], m[1]

    # 4. TDK C* metric MLCC (e.g. C1608X7R1H104K080AA, C1005X5R1A105K050BB)
    if m := re.fullmatch(
        r"C(0603|1005|1608|2012|3216|3225|4532|5750)(C0G|NP0|X5R|X7R|X6S|Y5V)"
        r"(0G|0J|1A|1C|1E|1V|1H|1J|2A|2E)(\d{3})([CDFGJKMZ])\w*",
        t,
    ):
        pkg = _METRIC[m[1]]
        material = "C0G" if m[2] == "NP0" else m[2]
        rating = {
            "0G": 4.0,
            "0J": 6.3,
            "1A": 10.0,
            "1C": 16.0,
            "1E": 25.0,
            "1V": 35.0,
            "1H": 50.0,
            "1J": 63.0,
            "2A": 100.0,
            "2E": 250.0,
        }[m[3]]
        return reactive(m[4]), rating, material, _TOL[m[5]], pkg

    # 5. Taiyo Yuden (e.g. LMK105BJ105KV-F, JMK107BJ106MA-T, EMK107BB7105KA-T)
    if m := re.fullmatch(
        r"([AJLETGUH])MK(063|105|107|212|316|325)"
        r"(CG|CH|BJ|BBJ|B7|BB7|C6|F)(\d{3})([CDFGJKMZ])[\w-]*",
        t,
    ):
        rating = {
            "A": 4.0,
            "J": 6.3,
            "L": 10.0,
            "E": 16.0,
            "T": 25.0,
            "G": 35.0,
            "U": 50.0,
            "H": 100.0,
        }[m[1]]
        pkg = {
            "063": "0201",
            "105": "0402",
            "107": "0603",
            "212": "0805",
            "316": "1206",
            "325": "1210",
        }[m[2]]
        material = {
            "CG": "C0G",
            "CH": "C0G",
            "BJ": "X5R",
            "BBJ": "X5R",
            "B7": "X7R",
            "BB7": "X7R",
            "C6": "X6S",
            "F": "Y5V",
        }[m[3]]
        return reactive(m[4]), rating, material, _TOL[m[5]], pkg

    # 6. Fenghua (风华高科) e.g. 0805B104K500NT, 0402CG120J500NT, 0402X105K100NT, FH0603B104K500NT
    if m := re.fullmatch(
        r"(?:FH)?(0201|0402|0603|0805|1206|1210)(CG|N|B|X|X5R|X7R|F)"
        r"(\d{3})([CDFGJKMZ])(\dR\d|\d{3})[A-Z]{2}\w*",
        t,
    ):
        material = {
            "CG": "C0G",
            "N": "C0G",
            "B": "X7R",
            "X": "X5R",
            "X5R": "X5R",
            "X7R": "X7R",
            "F": "Y5V",
        }[m[2]]
        rating = _decode_fenghua_voltage(m[5])
        return reactive(m[3]), rating, material, _TOL[m[4]], m[1]

    # 7. AVX TAJ / KEMET T491 molded tantalum (e.g. TAJB476K010RNJ, T491B476K010AT)
    if m := re.fullmatch(r"(?:TAJ|T491|T494|T495)([ABCDE])(\d{3})([JKM])(\d{3})\w*", t):
        pkg = f"CASE-{m[1]}"
        rating = float(int(m[4]))
        if rating > 0:
            return reactive(m[2]), rating, "TANTALUM", _TOL[m[3]], pkg

    # 8. KYOCERA AVX commercial/automotive MLCC (e.g. 06031C472K4T2A, 04023D105KAT2A)
    if m := re.fullmatch(
        r"(0201|0402|0603|0805|1206|1210|1812|2220)([46ZY3D5127])([ACDWG])"
        r"(\d{3}|\dR\d)([BCDFGJKMZ])[A4Q12][TU7Z9Q][24A-Z][A-Z0-9]*",
        t,
    ):
        rating = {
            "4": 4.0,
            "6": 6.3,
            "Z": 10.0,
            "Y": 16.0,
            "3": 25.0,
            "D": 35.0,
            "5": 50.0,
            "1": 100.0,
            "2": 200.0,
            "7": 500.0,
        }[m[2]]
        material = {"A": "C0G", "C": "X7R", "D": "X5R", "W": "X6S", "G": "Y5V"}[m[3]]
        return reactive(m[4]), rating, material, _TOL[m[5]], m[1]

    # 9. CapXon / Samxon / Chengxing aluminum electrolytic 3-digit pF + V
    #    (e.g. KM107M035E11RR -> 100uF 35V ±20% AL_ELEC; KF477M025 -> 470uF 25V)
    if m := re.fullmatch(
        r"(KM|KF|KL|KS|KH|GS|GF|SK|SKM|RVT|RVK|RVJ|VT|VE)(\d{2}[5-8])([KM])"
        r"(6R3|004|006|010|016|025|035|050|063|080|100|160|200|250|350|400|450)[\w-]*",
        t,
    ):
        rating = 6.3 if m[4] in {"6R3", "006"} else float(int(m[4]))
        pkg = "SMD-D6.3" if m[1] in {"RVT", "RVK", "RVJ", "VT", "VE"} else None
        return reactive(m[2]), rating, "AL_ELEC", _TOL[m[3]], pkg

    # 10. Aishi / conductive polymer solid aluminum electrolytic 2-char V + 3-digit uF
    #     (e.g. SPZ1VM101E08O00RAXXX -> 100uF 35V ±20% POLYMER)
    if m := re.fullmatch(
        r"(SPZ|SPC|SPD|SPG|SPM|SPV|APZ|APA|PCG|PCF|PLG|PFG)"
        r"(0E|0G|0J|1A|1C|1E|1V|1H|1J|2A)([KM])(\d{3}|\dR\d)[\w-]*",
        t,
    ):
        rating = {
            "0E": 2.5,
            "0G": 4.0,
            "0J": 6.3,
            "1A": 10.0,
            "1C": 16.0,
            "1E": 25.0,
            "1V": 35.0,
            "1H": 50.0,
            "1J": 63.0,
            "2A": 100.0,
        }[m[2]]
        cap_f = _decode_uf_code_f(m[4])
        if cap_f is not None:
            return cap_f, rating, "POLYMER", _TOL[m[3]], None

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

    @property
    def farads(self) -> float | None:
        return self.nominal

    @property
    def nominal_f(self) -> float | None:
        return self.nominal

    @property
    def rated_v(self) -> float | None:
        return self.rated

    @property
    def esr_ohm(self) -> float | None:
        return self.esr

    @property
    def esl_h(self) -> float | None:
        return self.esl

    def model(self, bias_v=0):
        ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
        allowed_diels = {
            "unknown",
            "C0G",
            "NP0",
            "X5R",
            "X7R",
            "X6S",
            "Y5V",
            "AL_ELEC",
            "TANTALUM",
            "POLYMER",
            "FILM",
            *ota_diels.keys(),
        }
        if not self.nominal or self.dielectric not in allowed_diels:
            return None
        kind = self.dielectric
        if kind == "NP0":
            kind = "C0G"
        if kind == "unknown":
            # Infer bulk dielectric when the package itself is clearly non-MLCC.
            if self.package.startswith("CASE-"):
                kind = "TANTALUM"
            elif self.package.startswith("POLYMER-"):
                kind = "POLYMER"
            elif (
                self.package.startswith(("SMD-D", "RADIAL"))
                or self.package == "CAP-TH"
            ):
                kind = "AL_ELEC"
            elif self.package == "unknown" or self.nominal > 100e-6:
                # Do not mislabel an unidentified bulk capacitor as a ceramic.
                return None
            else:
                kind = "C0G" if self.nominal <= 1e-9 else "X7R"

        esl_nh, esr_mohm = package_cap_rl(self.package)
        esr_ohm = esr_mohm * 1e-3
        if kind == "POLYMER" and self.package.startswith(("RADIAL", "CAP-TH", "SMD-D")):
            # Conductive polymer cans have ~30-40 mOhm ESR vs wet aluminum electrolytic cans.
            esr_ohm = min(esr_ohm, 0.035)
        if kind not in _BULK_DIELECTRICS and self.nominal <= 10e-9:
            esr_ohm = max(0.04, esr_ohm)
        spec = dict(
            nominal_f=self.nominal,
            dielectric=kind,
            esl_h=self.esl if self.esl is not None else esl_nh * 1e-9,
            esr_ohm=self.esr if self.esr is not None else esr_ohm,
        )
        if self.tolerance_pct is not None:
            spec["tolerance"] = f"{self.tolerance_pct:g}%"
        if self.rated:
            spec["rated_v"] = self.rated
        if kind not in NON_MLCC_DIELECTRICS:
            spec["rated_v"] = self.rated or _assumed_mlcc_rating_v(
                bias_v, self.nominal, self.package
            )
            spec["bias_curve"] = [
                [x, bias_factor(kind, self.package, x)] for x in (0.0, 0.25, 0.50, 0.75, 1.0)
            ]
        return spec


def assumed_rating(bias):
    target = abs(bias) * 1.8
    return next(
        (x for x in (6.3, 10, 16, 25, 35, 50, 63, 100, 200, 250) if x >= target),
        target,
    )


def _assumed_mlcc_rating_v(bias_v: float, nominal_f: float, size: str) -> float:
    base = assumed_rating(bias_v)
    if size not in _MLCC_BIAS_DEPTH or nominal_f <= 0.0 or nominal_f > 100.0e-6:
        return base
    if nominal_f <= 1.0e-9:
        floor_v = 25.0 if size == "0201" else 50.0
    elif nominal_f <= 1.2e-7:
        floor_v = 16.0 if size in {"0201", "0402"} else 25.0
    elif nominal_f <= 1.2e-6:
        if size == "0201":
            floor_v = 6.3
        elif size == "0402":
            floor_v = 10.0
        elif size == "0603":
            floor_v = 16.0
        else:
            floor_v = 25.0
    elif nominal_f <= 1.2e-5:
        floor_v = 6.3 if size in {"0201", "0402"} else (10.0 if size in {"0603", "0805"} else 16.0)
    else:
        floor_v = 6.3 if size in {"0201", "0402", "0603"} else (10.0 if size == "0805" else 16.0)
    return max(base, floor_v)


def bias_factor(kind, size, fraction):
    kind_norm = str(kind or "").strip().upper()
    if kind_norm in NON_MLCC_DIELECTRICS:
        return 1.0
    pkg_map = _effective_package()
    depth = pkg_map.get(size, (0, 0, 0.7))[2]
    scales = {"X5R": 1.05, "X7R": 0.9, "X6S": 1.1, "Y5V": 1.3}
    ota_diels = get_ota_domain("passive_models").get("dielectrics") or {}
    for dk, spec in ota_diels.items():
        scales[dk] = spec.get("bias_scale", 1.0)
    scale = scales.get(kind_norm, 0.0)
    return 1 - min(0.95, depth * scale * min(abs(fraction), 1) ** 1.25)


def capacitor_fields(comp: Component) -> CapFields:
    """Only consume selected electronics fields. Never search paths, UUIDs or arbitrary notes."""
    source = {**comp.attributes, **device_attributes(comp.attributes)}
    attrs = {re.sub(r"[ _-]", "", k).lower(): _normalized(v) for k, v in source.items()}

    def get(*keys):
        return next((attrs[k] for k in keys if attrs.get(k)), "")

    primary = get("capacitance", "容值", "电容量") or _normalized(comp.value) or get("value")
    if comp.dnp or primary.strip().upper() in {
        "NC",
        "DNP",
        "DNI",
        "NM",
        "NS",
        "NF",
        "OPEN",
        "NO CONNECT",
        "NOT POPULATED",
        "未焊接",
        "不贴",
        "不焊",
    }:
        return CapFields(None, None, "unknown", None, "unknown", None, None, "dnp")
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

    coded = _coded_part(mpn) if mpn else (None,) * 5
    if not coded[0] and mpn and any(ch in mpn for ch in " ,/"):
        for tok in re.split(r"[\s,/]+", mpn):
            coded = _coded_part(tok)
            if coded[0]:
                break
    if not coded[0] and primary:
        coded = _coded_part(primary.upper())
    evidence = "mpn" if coded[0] else ""
    if not coded[0] and supplier in _effective_catalog():
        coded = _coded_part(supplier)
        evidence = "lcsc"

    # Consult datasheet calibration catalog for exact verified caps (e.g. TAJB476K010RNJ)
    cat_match = lookup_passive_spec(
        refdes=comp.refdes,
        value=primary,
        mpn=mpn,
        name=comp.part_class,
        footprint=comp.footprint_name or comp.footprint,
        description=product,
        attributes=comp.attributes,
    )
    cat_params = (
        cat_match.params if (cat_match is not None and cat_match.category == "passive_mlcc") else {}
    )

    title_text = get("title", "name")
    product_no_tol = re.sub(
        r"(?:±|\+/-)\s*\d+(?:\.\d+)?\s*[pnuµμ]?F\b", " ", product, flags=re.I
    )
    nominal = reactive(primary) or reactive(product_no_tol)
    if not nominal and primary:
        for tok in re.split(r"[\s_,/]+", primary):
            if re.search(
                r"[pPnNuUm][fF]?$|\d[pPnNuUmrR]\d|^[1-9]\d[0-8][FfGgJjKkMmZz]$",
                tok,
            ):
                cand = reactive(tok)
                if cand is not None:
                    nominal = cand
                    break
    # A tolerance letter or voltage slash disambiguates an EIA 3-digit token from a 4-digit package.
    code = re.search(
        r"(?<![0-9a-z])(\d{3})([FGJKM])(?![0-9a-z])", primary + " " + product_no_tol, re.I
    )
    if not nominal and code:
        nominal = reactive(code[1])
    if not nominal and (
        eia_m := re.match(r"^\s*([1-9]\d[0-7])\s*(?:[/, ]\s*\d+(?:\.\d+)?\s*V|$)", primary, re.I)
    ):
        nominal = reactive(eia_m[1])
    if not nominal and title_text:
        # Device titles often contain capacitance, e.g. '4.7uF_C0805' or '0.1u'.
        nominal = reactive(title_text)
        if not nominal:
            for tok in re.split(r"[\s_,/]+", title_text):
                if re.search(r"[pnuµμm]f?$|\d[pnuµμ]\d", tok, re.I):
                    cand = reactive(tok)
                    if cand is not None:
                        nominal = cand
                        break
    if nominal and coded[0] and not math.isclose(nominal, coded[0], rel_tol=1e-6):
        coded = (None,) * 5
        evidence = "conflicting_part_ignored"
    nominal = nominal or coded[0]
    if nominal is None and cat_params.get("capacitance_uf") is not None:
        nominal = float(cat_params["capacitance_uf"]) * 1e-6
        evidence = evidence or "datasheet_catalog"

    explicit = get("ratedvoltage", "ratedvoltagev", "voltagerating", "voltage", "额定电压", "耐压")
    rated = quantity(explicit, "V(?:DC)?", bare=True)
    text = " ".join((primary, product, title_text))
    if not rated:
        matched = re.search(
            r"(?:额定电压|耐压|rated voltage)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*V", text, re.I
        )
        rated = float(matched[1]) if matched else quantity(text, "V(?:DC)?")
        if not rated and (m := re.search(r"(?<![0-9a-z])(\d{1,2})V(\d)(?![0-9a-z])", text, re.I)):
            rated = float(m[1] + "." + m[2])
        rated = rated or coded[1]
        if not rated and cat_params.get("rated_v") is not None:
            rated = float(cat_params["rated_v"])
    if rated is not None and not 0 < rated <= 10000:
        rated = None

    material = _MATERIAL.search(
        " ".join((get("dielectric", "temperaturecoefficient", "介质", "温度系数"), text, mpn))
    )
    if material:
        kind = _normalize_dielectric_token(material[0])
    elif coded[2]:
        kind = _normalize_dielectric_token(coded[2])
    elif cat_params.get("dielectric"):
        kind = _normalize_dielectric_token(str(cat_params["dielectric"]))
    else:
        kind = "unknown"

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

    # Upgrade dielectric from bulk package when not explicitly stated on the BOM.
    if kind == "unknown":
        if package.startswith("CASE-"):
            kind = "TANTALUM"
        elif package.startswith("POLYMER-"):
            kind = "POLYMER"
        elif package.startswith(("SMD-D", "RADIAL")) or package == "CAP-TH":
            kind = "AL_ELEC"
    elif kind == "TANTALUM" and package in {"1206", "1210", "1812", "2220"}:
        # Molded tantalum EIA footprints (1206=3216 Case-A, 1210=3528 Case-B, etc.)
        package = {"1206": "CASE-A", "1210": "CASE-B", "1812": "CASE-C", "2220": "CASE-D"}[package]
    elif kind == "POLYMER" and package.startswith("CASE-"):
        # Polymer molded case (e.g. CASE-D polymer) has much lower ESR than MnO2 tantalum.
        package = "POLYMER-D" if package in {"CASE-C", "CASE-D", "CASE-E"} else "POLYMER-B"
    elif package == "unknown" and kind in _BULK_DIELECTRICS:
        package = {"AL_ELEC": "CAP-TH", "TANTALUM": "CASE-B", "POLYMER": "POLYMER-D"}.get(
            kind, "unknown"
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
    if tol is None and cat_params.get("vtol_pct") is not None:
        tol = float(cat_params["vtol_pct"])

    esr = resistance(get("esr", "esrohm", "等效串联电阻"), milli_m=True)
    if esr is None and cat_params.get("esr_mohm") is not None:
        esr = float(cat_params["esr_mohm"]) * 1e-3
        evidence = evidence or "datasheet_catalog"
    esl = quantity(get("esl", "eslh", "等效串联电感"), "H", bare=True)
    if not esl or esl < 0:
        esl = None
    return CapFields(nominal, rated, kind, tol, package, esr, esl, evidence or "fields")


# ---------------------------------------------------------------------------
# Ferrite Bead & Power Inductor lookup helpers (backed by component_catalog)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FerriteBeadSpec:
    """Resolved ferrite bead / CMC electrical parameters with explicit provenance."""

    mpn: str
    z_100mhz_ohm: float | None
    dcr_ohm: float | None
    i_rated_a: float | None
    esl_nh: float | None
    package: str
    source: str
    confidence: str
    basis: str
    datasheet_ref: str = ""


@dataclass(frozen=True, slots=True)
class InductorSpec:
    """Resolved power inductor electrical parameters with explicit provenance."""

    mpn: str
    inductance_h: float | None
    dcr_ohm: float | None
    i_sat_a: float | None
    i_rms_a: float | None
    package: str
    source: str
    confidence: str
    basis: str
    datasheet_ref: str = ""


def _effective_bead_esl_nh(z_100mhz_ohm: float) -> float:
    """Effective low-frequency inductance L = Z / (2*pi*100MHz) in nH before crossover."""
    return round(float(z_100mhz_ohm) / (2.0 * math.pi * 0.1), 1)


def _component_attr_lookup(comp: Component) -> tuple[dict[str, str], str, str]:
    source = {**comp.attributes, **device_attributes(comp.attributes)}
    attrs = {re.sub(r"[ _-]", "", k).lower(): _normalized(v) for k, v in source.items()}
    mpn = next(
        (
            attrs[k]
            for k in ("model", "manufacturerpart", "manufacturerpartnumber", "mpn", "型号", "title")
            if attrs.get(k)
        ),
        "",
    )
    desc_keys = (
        "partname",
        "productname",
        "lcscpartname",
        "商品名称",
        "商品名",
        "description",
        "描述",
    )
    desc = " ".join(attrs[k] for k in desc_keys if attrs.get(k))
    return attrs, mpn, desc


def ferrite_bead_fields(comp: Component) -> FerriteBeadSpec | None:
    """Resolve ferrite bead / CMC parameters from ``component_catalog`` or MPN/attributes."""
    attrs, mpn, desc = _component_attr_lookup(comp)
    text = " ".join(p for p in (comp.value, mpn, desc, comp.part_class) if p)
    pkg = (
        _size(
            " ".join(
                p
                for p in (
                    attrs.get("package", ""),
                    attrs.get("封装", ""),
                    comp.footprint_name,
                    comp.footprint,
                )
                if p
            )
        )
        or "unknown"
    )
    dcr_raw = attrs.get("dcr", "") or attrs.get("dcrohm", "") or attrs.get("直流电阻", "")
    dcr_attr = resistance(dcr_raw, milli_m=True)

    # 1. Datasheet-verified catalog match
    match = lookup_passive_spec(
        refdes=comp.refdes,
        value=comp.value,
        mpn=mpn,
        name=comp.part_class,
        footprint=comp.footprint_name or comp.footprint,
        description=desc,
        attributes=comp.attributes,
    )
    if match is not None and match.category == "passive_ferrite":
        z100 = match.params.get("z_100mhz_ohm")
        dcr_mohm = match.params.get("dcr_mohm")
        dcr_ohm = (
            dcr_attr
            if dcr_attr is not None
            else (float(dcr_mohm) * 1e-3 if dcr_mohm is not None else None)
        )
        i_rated = match.params.get("iout_max_a")
        esl_nh = _effective_bead_esl_nh(float(z100)) if z100 is not None else None
        return FerriteBeadSpec(
            mpn=mpn or match.canonical_name,
            z_100mhz_ohm=float(z100) if z100 is not None else None,
            dcr_ohm=dcr_ohm,
            i_rated_a=float(i_rated) if i_rated is not None else None,
            esl_nh=esl_nh,
            package=pkg,
            source="datasheet_catalog",
            confidence=match.confidence,
            basis=f"{match.canonical_name} ({match.datasheet_ref})",
            datasheet_ref=match.datasheet_ref,
        )

    # 2. Decode standard ferrite bead MPN prefixes (BLM*, MPZ*, GZ*, UPZ*, CBW*)
    if m := _BEAD_MPN_RE.search(text):
        z100 = float(int(m[4]) * (10 ** int(m[5])))
        size_code = m[1] or m[2] or m[3] or ""
        mpn_pkg = {
            "03": "0201",
            "15": "0402",
            "18": "0603",
            "21": "0805",
            "31": "1206",
            "1005": "0402",
            "1608": "0603",
            "2012": "0805",
            "201209": "0805",
        }.get(size_code, pkg)
        return FerriteBeadSpec(
            mpn=mpn or m.group(0),
            z_100mhz_ohm=z100,
            dcr_ohm=dcr_attr,
            i_rated_a=None,
            esl_nh=_effective_bead_esl_nh(z100),
            package=mpn_pkg,
            source="board_attribute",
            confidence="medium",
            basis=f"Decoded ferrite bead MPN {m.group(0)}: Z={z100:g} Ohm @ 100 MHz",
        )

    # 3. Explicit "600Ω@100MHz" style value/description on FB/B/L refdes
    if m := _BEAD_Z_TEXT_RE.search(_normalized(text)):
        z100 = float(m[1])
        return FerriteBeadSpec(
            mpn=mpn or comp.value,
            z_100mhz_ohm=z100,
            dcr_ohm=dcr_attr,
            i_rated_a=None,
            esl_nh=_effective_bead_esl_nh(z100),
            package=pkg,
            source="board_attribute",
            confidence="medium",
            basis=f"Parsed board bead spec: Z={z100:g} Ohm @ 100 MHz",
        )

    return None


def _decode_inductor_code_h(code: str) -> float | None:
    c = code.upper()
    if "R" in c:
        try:
            return float(c.replace("R", ".")) * 1e-6
        except ValueError:
            return None
    if len(c) == 3 and c.isdigit():
        return float(int(c[:2]) * (10 ** int(c[2]))) * 1e-6
    return None


def inductor_fields(comp: Component) -> InductorSpec | None:
    """Resolve power inductor parameters from ``component_catalog`` or MPN/value/attributes."""
    attrs, mpn, desc = _component_attr_lookup(comp)
    text = " ".join(p for p in (comp.value, mpn, desc, comp.part_class) if p)
    pkg = (
        _size(
            " ".join(
                p
                for p in (
                    attrs.get("package", ""),
                    attrs.get("封装", ""),
                    comp.footprint_name,
                    comp.footprint,
                )
                if p
            )
        )
        or (comp.footprint_name or comp.footprint or "unknown")
    )
    dcr_raw = attrs.get("dcr", "") or attrs.get("dcrohm", "") or attrs.get("直流电阻", "")
    dcr_attr = resistance(dcr_raw, milli_m=True)
    val_h = reactive(comp.value, inductor=True) or reactive(desc, inductor=True)
    if val_h is None and comp.value:
        for tok in re.split(r"[\s_,/]+", _normalized(comp.value)):
            if re.search(r"[pPnNuUm][hH]?$|\d[pPnNuUmrR]\d", tok):
                cand = reactive(tok, inductor=True)
                if cand is not None:
                    val_h = cand
                    break

    # 1. Datasheet-verified catalog match
    match = lookup_passive_spec(
        refdes=comp.refdes,
        value=comp.value,
        mpn=mpn,
        name=comp.part_class,
        footprint=comp.footprint_name or comp.footprint,
        description=desc,
        attributes=comp.attributes,
    )
    if match is not None and match.category == "passive_inductor":
        ind_uh = match.params.get("inductance_uh")
        ind_h = float(ind_uh) * 1e-6 if ind_uh is not None else val_h
        dcr_mohm = match.params.get("dcr_mohm")
        dcr_ohm = (
            dcr_attr
            if dcr_attr is not None
            else (float(dcr_mohm) * 1e-3 if dcr_mohm is not None else None)
        )
        i_sat = match.params.get("i_sat_a")
        i_rms = match.params.get("i_rms_a") or match.params.get("iout_max_a")
        return InductorSpec(
            mpn=mpn or match.canonical_name,
            inductance_h=ind_h,
            dcr_ohm=dcr_ohm,
            i_sat_a=float(i_sat) if i_sat is not None else None,
            i_rms_a=float(i_rms) if i_rms is not None else None,
            package=pkg,
            source="datasheet_catalog",
            confidence=match.confidence,
            basis=f"{match.canonical_name} ({match.datasheet_ref})",
            datasheet_ref=match.datasheet_ref,
        )

    # 2. Decode standard power inductor MPNs (DFE*, SWPA*, FXL*, FNR*, CDRH*, NR*)
    if m := _IND_MPN_VALUE_RE.search(text):
        ind_h = val_h or _decode_inductor_code_h(m[1])
        return InductorSpec(
            mpn=mpn or m.group(0),
            inductance_h=ind_h,
            dcr_ohm=dcr_attr,
            i_sat_a=None,
            i_rms_a=None,
            package=pkg,
            source="board_attribute",
            confidence="medium",
            basis=f"Decoded power inductor MPN {m.group(0)}",
        )

    # 3. Direct value parsing on inductor refdes (L*)
    if val_h is not None and (comp.refdes.upper().startswith("L") or dcr_attr is not None):
        return InductorSpec(
            mpn=mpn or comp.value,
            inductance_h=val_h,
            dcr_ohm=dcr_attr,
            i_sat_a=None,
            i_rms_a=None,
            package=pkg,
            source="board_attribute",
            confidence="medium",
            basis=f"Parsed board inductor value {val_h * 1e6:g} uH",
        )

    return None
