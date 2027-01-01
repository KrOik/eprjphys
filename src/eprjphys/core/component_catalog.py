"""Unified datasheet-verified component calibration catalog and fast MPN matcher.

Every numerical parameter in the embedded catalog originates from a real
manufacturer datasheet (cited via ``datasheet_ref`` and ``source_url``).
Unverified parameters are omitted rather than fabricated.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.resources import files
from typing import Any

# Unified provenance taxonomy shared across Backend -> HTTP JSON -> UI.
VALID_PROVENANCE_SOURCES: frozenset[str] = frozenset(
    {
        "user",
        "board_attribute",
        "schematic_divider",
        "datasheet_catalog",
        "interface_profile",
        "power_tree_derived",
        "package_template",
        "heuristic_default",
    }
)
VALID_CONFIDENCE_LEVELS: frozenset[str] = frozenset({"high", "medium", "low"})

_REGULATOR_CATEGORIES: frozenset[str] = frozenset(
    {"ldo", "power_regulator", "load_switch", "charger_pmic", "usb_pd"}
)
_LOAD_CATEGORIES: frozenset[str] = frozenset(
    {
        "mcu_soc",
        "fpga",
        "memory",
        "eth_phy",
        "rf_wireless",
        "usb_bridge",
        "transceiver",
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "motor_gate_driver",
    }
)
_AGGRESSOR_CATEGORIES: frozenset[str] = frozenset(
    {
        "power_regulator",
        "motor_gate_driver",
        "eth_phy",
        "usb_bridge",
        "transceiver",
        "clock_osc",
        "diode_mosfet",
        "charger_pmic",
    }
)
_VICTIM_CATEGORIES: frozenset[str] = frozenset(
    {"analog_adc_dac", "opamp_vref", "sensor", "audio", "rf_wireless", "clock_osc"}
)
_PASSIVE_CATEGORIES: frozenset[str] = frozenset(
    {"passive_mlcc", "passive_ferrite", "passive_inductor"}
)
_ESD_CATEGORIES: frozenset[str] = frozenset({"esd_tvs"})
_ACTIVE_IC_CATEGORIES: frozenset[str] = frozenset(
    {
        "ldo",
        "power_regulator",
        "load_switch",
        "charger_pmic",
        "usb_pd",
        "mcu_soc",
        "fpga",
        "memory",
        "eth_phy",
        "rf_wireless",
        "usb_bridge",
        "transceiver",
        "analog_adc_dac",
        "opamp_vref",
        "sensor",
        "audio",
        "motor_gate_driver",
    }
)

_MPN_ATTR_KEYS: tuple[str, ...] = (
    "mpn",
    "manufacturerpart",
    "manufacturerpartnumber",
    "model",
    "型号",
    "partnumber",
    "device",
)
_DESC_ATTR_KEYS: tuple[str, ...] = (
    "partname",
    "productname",
    "lcscpartname",
    "商品名称",
    "商品名",
    "description",
    "描述",
    "comment",
)
_PASSIVE_RC_REF_RE = re.compile(r"^[RC]\d+", re.I)
_LETTERED_CAP_REF_RE = re.compile(r"^C[A-Z]{1,4}\d+$", re.I)
_NON_CAP_REF_RE = re.compile(
    r"^(?:J|CN|CON|CONN|P|USB(?:[-_]?[A-Z])?|TYPE[-_]?C|FPC|FFC|HDR|X|CARD|TF|SD|AUDIO|JK|RF|"
    r"LCD|IPSLCD|ANT|RJ|LAN|ETH|SFP|HDMI|DCJ|DC|PWR|XT|BAT|BT|TB|TERM|RCA|BNC|SMA|XLR|"
    r"CH|CLK|COM|CPU|CRYS|CAP)(?:\d+|\?|$)",
    re.I,
)
_CAP_FP_RE = re.compile(
    r"(?:^|[_.\-])(?:C_?(?:0201|0402|0603|0805|1206|1210|1812|2220)|CAP-(?:TH|SMD|D\d)|"
    r"SMD-?D\d|CASE-[A-E]|EIA-\d{4})(?:$|[_.\-])",
    re.I,
)
_NON_CAP_UNAMBIGUOUS_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:"
    r"SOD-?(?:123|323|523|882|923)(?:F|FL|W|HE|X)?|DO-?214(?:A[ABC]?|B|C)?|"
    r"SM[ABCF](?:F|FL|FJ)?|SMAJ\d+(?:\.\d+)?[A-Z]*|SMBJ\d+(?:\.\d+)?[A-Z]*|"
    r"SMCJ\d+(?:\.\d+)?[A-Z]*|SMF\d+(?:\.\d+)?[A-Z]*|TVS|ESD|"
    r"LED(?:0402|0603|0805|1206|-SMD|-TH)\w*|WS2812\w*|"
    r"SW-(?:SMD|TH)|KEY-(?:SMD|TH)|TACT|BUTTON|RELAY|继电器|"
    r"IND-(?:SMD|TH)|L(?:0402|0603|0805|1206)|"
    r"CONN-(?:TH|SMD)|HDR-(?:TH|SMD|F|M)|PIN-?HDR|USB-[AC]-?(?:TH|SMD)|"
    r"TYPE-?C-(?:SMD|TH|\d+P)|XT30\w*|XT60\w*|DC-IN-(?:TH|SMD)|WAFER|KF128\w*|KF301\w*|"
    r"2EDG\w*|PZ254\w*|XH-?\d|XH2\.54|GH1\.25|RJ45-(?:TH|SMD)|FPC-(?:SMD|TH)|ANT-(?:TH|SMD)|"
    r"SMA-(?:SMD|TH)|BNC\d*|RCA|XLR|IDC-(?:TH|SMD)|TF-SMD|BAT-SMD|AUDIO-(?:SMD|TH)|"
    r"SSD1306|OLED|\d+\.\d+寸?TFT|TFT-?LCD"
    r")(?:$|[\s_./-])|"
    r"(?:ICSRC6508|MY-PBZ|SHIELD|屏蔽罩|弹片|螺钉孔|螺丝|M\d+(?:\.\d+)?螺丝)",
    re.I,
)
_NON_CAP_LETTERED_FP_RE = re.compile(
    r"(?:^|[\s_./-])(?:CONN|HDR|HEADER|WAFER|AUDIO|JACK|USB|RJ45|TF-|FPC|FFC|"
    r"R_?(?:0201|0402|0603|0805|1206|1210|2010|2512)|RES(?:-ADJ)?|RK097\w*|POT(?:ENTIOMETER)?|"
    r"IND|SOD|SOT|QFN|QFP|SOIC|SOP|DIP)(?:$|[\s_./\d-])",
    re.I,
)
_RES_VAL_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*(?:[kKmM]?[Ω]|OHM|K|M|R)\s*$", re.I)
_IND_VAL_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*[nuµμm]H\b", re.I)
_CAP_VAL_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*(?:[pnuµμm]F?)\b", re.I)
_REGEX_META_RE = re.compile(r"\\b|\\w\*|\\w\+|\\d\+|\(\?:|\(\?!|\(\?=|[\\()\[\]?*+^$|.]")
_ATTR_KEY_STRIP_TRANS = str.maketrans("", "", " _-")
_WANTED_ATTR_KEYS: frozenset[str] = frozenset(_MPN_ATTR_KEYS) | frozenset(_DESC_ATTR_KEYS)


@lru_cache(maxsize=32)
def _compile_cap_ref_re(
    allow_unannotated: bool,
    allow_safety_cx: bool,
    strict_suffix: bool,
    case_sensitive: bool,
) -> re.Pattern[str]:
    prefix = r"C(?:X)?" if allow_safety_cx else r"C"
    num = r"(?:\d+|\?)" if allow_unannotated else r"\d+"
    tail = r"[A-Z]?$" if strict_suffix else ""
    flags = 0 if case_sensitive else re.I
    return re.compile(rf"^{prefix}{num}{tail}", flags)


@lru_cache(maxsize=32)
def _compile_ic_ref_re(
    allow_unannotated: bool,
    include_regulators: bool,
    include_mcu: bool,
    case_sensitive: bool,
) -> re.Pattern[str]:
    prefixes = ["U", "IC"]
    if include_regulators:
        prefixes.extend(("VR", "REG"))
    if include_mcu:
        prefixes.append("MCU")
    num = r"(?:\d+|\?)" if allow_unannotated else r"\d+"
    flags = 0 if case_sensitive else re.I
    return re.compile(rf"^(?:{'|'.join(prefixes)}){num}", flags)


def is_capacitor_ref(
    ref: str,
    *,
    allow_unannotated: bool = False,
    allow_safety_cx: bool = True,
    strict_suffix: bool = False,
    case_sensitive: bool = False,
) -> bool:
    """Return True if *ref* is a canonical capacitor designator (e.g. ``C1``, ``C1A``, ``CX1``).

    Rejects connectors such as ``CN1`` and ``CON1``. Set *allow_unannotated* to
    accept ``C?``/``CX?``, *allow_safety_cx* to control ``CX*`` safety
    capacitors, *strict_suffix* to require at most one trailing letter, and
    *case_sensitive* to disable case-insensitive matching.
    """
    cleaned = (ref or "").strip()
    if not cleaned:
        return False
    pattern = _compile_cap_ref_re(
        allow_unannotated, allow_safety_cx, strict_suffix, case_sensitive
    )
    return bool(pattern.match(cleaned))


def is_capacitor_component(
    ref: str,
    comp: Any = None,
    *,
    allow_unannotated: bool = True,
    allow_safety_cx: bool = True,
    exclude_dnp: bool = False,
    require_component: bool = False,
    has_capacitance: Callable[[Any], bool] | None = None,
) -> bool:
    """Return True for capacitor components (``C1``, ``C1A``, ``CX1``, ``CL1``), excluding connectors/resistors."""
    cleaned = (ref or "").strip()
    if not cleaned:
        return False
    if comp is None:
        if require_component:
            return False
    elif exclude_dnp and bool(getattr(comp, "dnp", False)):
        return False
    if _NON_CAP_REF_RE.match(cleaned):
        return False

    fp = ""
    val = ""
    if comp is not None:
        fp = str(
            getattr(comp, "footprint_name", None) or getattr(comp, "footprint", None) or ""
        ).strip()
        val = str(getattr(comp, "value", None) or "").strip()
        # Reject unambiguous non-capacitor footprints (allow R0402/R0603 on numbered C* since
        # many EDA libraries reuse 2-pad SMD resistor footprints for MLCC capacitors).
        if fp and _NON_CAP_UNAMBIGUOUS_FP_RE.search(fp):
            return False
        if val and (_RES_VAL_RE.match(val) or _IND_VAL_RE.match(val)):
            return False

    if is_capacitor_ref(
        cleaned,
        allow_unannotated=allow_unannotated,
        allow_safety_cx=allow_safety_cx,
    ):
        return True

    if comp is None or not cleaned.upper().startswith("C"):
        return False
    if fp and _NON_CAP_LETTERED_FP_RE.search(fp):
        return False
    if _LETTERED_CAP_REF_RE.match(cleaned):
        if fp and _CAP_FP_RE.search(fp):
            return True
        if val and _CAP_VAL_RE.match(val):
            return True
    if has_capacitance is not None:
        return bool(has_capacitance(comp))
    return False


def is_ic_ref(
    ref: str,
    *,
    allow_unannotated: bool = False,
    include_regulators: bool = False,
    include_mcu: bool = False,
    case_sensitive: bool = False,
) -> bool:
    """Return True if *ref* is an IC designator (``U*``, ``IC*``, and optional ``VR*``/``REG*``/``MCU*``)."""
    cleaned = (ref or "").strip()
    if not cleaned:
        return False
    pattern = _compile_ic_ref_re(
        allow_unannotated, include_regulators, include_mcu, case_sensitive
    )
    return bool(pattern.match(cleaned))


@dataclass(frozen=True, slots=True)
class ProvenanceField:
    """Unified per-field provenance wrapper matching ``{value, source, confidence, basis}``."""

    value: Any
    source: str
    confidence: str
    basis: str

    def __post_init__(self) -> None:
        if self.confidence not in VALID_CONFIDENCE_LEVELS:
            raise ValueError(
                f"Invalid confidence {self.confidence!r}; expected one of "
                f"{sorted(VALID_CONFIDENCE_LEVELS)}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "source": self.source,
            "confidence": self.confidence,
            "basis": self.basis,
        }


def make_provenance(value: Any, source: str, confidence: str, basis: str) -> dict[str, Any]:
    """Build a unified provenance dict ``{value, source, confidence, basis}``."""
    return ProvenanceField(
        value=value,
        source=source,
        confidence=confidence,
        basis=basis,
    ).to_dict()


@dataclass(frozen=True, slots=True)
class ComponentSpecMatch:
    """Datasheet-backed component match from the embedded calibration catalog."""

    entry_id: str
    canonical_name: str
    family: str
    manufacturer: str
    category: str
    roles: tuple[str, ...]
    topology: str | None
    params: dict[str, Any]
    thermal: dict[str, Any]
    notes: str
    datasheet_ref: str
    source_url: str
    verification_level: str
    matched_pattern: str
    matched_text: str
    match_field: str
    confidence: str

    def provenance(
        self,
        param_key: str | None = None,
        *,
        value: Any = None,
        basis: str | None = None,
    ) -> dict[str, Any]:
        """Build a unified ``{value, source, confidence, basis}`` provenance dict for a field."""
        if value is None and param_key is not None:
            if param_key in self.params:
                value = self.params[param_key]
            elif param_key in self.thermal:
                value = self.thermal[param_key]
        if basis is None:
            detail = f"{param_key}={value}" if param_key is not None else self.canonical_name
            basis = f"{self.canonical_name} ({self.datasheet_ref}): {detail}"
        return make_provenance(
            value=value,
            source="datasheet_catalog",
            confidence=self.confidence,
            basis=basis,
        )


@dataclass(frozen=True, slots=True)
class _CompiledEntry:
    entry: dict[str, Any]
    regex: re.Pattern[str]
    aliases_upper: frozenset[str]
    literal_specificity: int
    is_datasheet_verified: bool


def _literal_specificity(pattern: str, part_family: str) -> int:
    """Estimate literal specificity of a regex pattern so specific MPNs beat broad prefixes."""
    stripped = _REGEX_META_RE.sub("", pattern)
    return max(len(stripped), len(part_family.strip()))


def _norm_token(text: str) -> str:
    return " ".join(str(text or "").split()).upper()


@lru_cache(maxsize=1)
def _load_catalog_payload() -> dict[str, Any]:
    raw = files("eprjphys.core.data").joinpath("datasheet_catalog.json").read_text(encoding="utf-8")
    return json.loads(raw)


@lru_cache(maxsize=1)
def _compiled_catalog() -> tuple[tuple[_CompiledEntry, ...], dict[str, _CompiledEntry]]:
    payload = _load_catalog_payload()
    compiled: list[_CompiledEntry] = []
    alias_index: dict[str, _CompiledEntry] = {}
    for raw_entry in payload.get("entries", ()):
        pattern_str = str(raw_entry["mpn_regex"])
        rx = re.compile(pattern_str, re.I)
        aliases = frozenset(_norm_token(a) for a in raw_entry.get("aliases", ()) if str(a).strip())
        item = _CompiledEntry(
            entry=raw_entry,
            regex=rx,
            aliases_upper=aliases,
            literal_specificity=_literal_specificity(pattern_str, str(raw_entry["part_family"])),
            is_datasheet_verified=raw_entry.get("verification_level") == "datasheet_verified",
        )
        compiled.append(item)
        for alias in aliases:
            prev = alias_index.get(alias)
            if prev is None or item.literal_specificity > prev.literal_specificity:
                alias_index[alias] = item
    # Pre-sort by descending specificity so ties break deterministically.
    compiled.sort(
        key=lambda x: (x.is_datasheet_verified, x.literal_specificity, x.entry["id"]),
        reverse=True,
    )
    return tuple(compiled), alias_index


def catalog_entries() -> tuple[dict[str, Any], ...]:
    """Return all raw datasheet-verified catalog entries."""
    compiled, _ = _compiled_catalog()
    return tuple(item.entry for item in compiled)


def catalog_summary() -> dict[str, Any]:
    """Return summary counts and schema metadata for the embedded calibration catalog."""
    payload = _load_catalog_payload()
    entries = payload.get("entries", ())
    by_category: dict[str, int] = {}
    by_verification: dict[str, int] = {}
    for entry in entries:
        cat = str(entry.get("category", "unknown"))
        by_category[cat] = by_category.get(cat, 0) + 1
        lvl = str(entry.get("verification_level", "unknown"))
        by_verification[lvl] = by_verification.get(lvl, 0) + 1
    return {
        "schema_version": str(payload.get("schema_version", "1.0")),
        "total_entries": len(entries),
        "counts_by_category": dict(sorted(by_category.items())),
        "counts_by_verification_level": dict(sorted(by_verification.items())),
    }


def _extract_attr_fields(attributes: Mapping[str, Any] | None) -> tuple[str, str]:
    if not attributes:
        return "", ""
    norm_attrs: dict[str, str] = {}
    wanted = _WANTED_ATTR_KEYS
    trans = _ATTR_KEY_STRIP_TRANS
    for key, val in attributes.items():
        if val is None or isinstance(val, (dict, list, tuple)):
            continue
        nk = (key if type(key) is str else str(key)).translate(trans).lower()
        if nk not in wanted or nk in norm_attrs:
            continue
        text = str(val).strip()
        if text:
            norm_attrs[nk] = text
    # Also flatten nested JLC "device" attribute dict if present.
    nested_dev = attributes.get("device")
    if isinstance(nested_dev, Mapping):
        for key, val in nested_dev.items():
            if val is None or isinstance(val, (dict, list, tuple)):
                continue
            nk = (key if type(key) is str else str(key)).translate(trans).lower()
            if nk not in wanted or nk in norm_attrs:
                continue
            text = str(val).strip()
            if text:
                norm_attrs[nk] = text
    if not norm_attrs:
        return "", ""
    mpn_parts = [norm_attrs[k] for k in _MPN_ATTR_KEYS if k in norm_attrs]
    desc_parts = [norm_attrs[k] for k in _DESC_ATTR_KEYS if k in norm_attrs]
    return " ".join(dict.fromkeys(mpn_parts)), " ".join(dict.fromkeys(desc_parts))


def _unpack_component_args(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> tuple[str, str, str, str, str, str, Mapping[str, Any] | None]:
    if component is not None:
        refdes = refdes or str(getattr(component, "refdes", "") or "")
        value = value or str(getattr(component, "value", "") or "")
        footprint = (
            footprint
            or str(getattr(component, "footprint_name", "") or "")
            or str(getattr(component, "footprint", "") or "")
        )
        name = name or str(getattr(component, "part_class", "") or "")
        if attributes is None:
            attributes = getattr(component, "attributes", None)
    return refdes, value, mpn, name, footprint, description, attributes


def _refdes_class(refdes: str) -> str:
    """Encode the 3-state refdes rejection class: ``"C"`` (cap), ``"R"`` (resistor), or ``""``."""
    ref = refdes.strip()
    if not ref:
        return ""
    if is_capacitor_ref(ref):
        return "C"
    if _PASSIVE_RC_REF_RE.match(ref):
        return "R"
    return ""


def _should_reject_by_ref_class(
    ref_class: str,
    entry: dict[str, Any],
    matched_text: str,
    match_field: str,
) -> bool:
    if not ref_class:
        return False
    # Guard marking-only alias '662K' against matching a 662kOhm resistor (R*) or cap (C*).
    if (
        entry["id"] == "ldo_xc6206_662k"
        and ref_class in {"C", "R"}
        and matched_text.strip().upper() == "662K"
    ):
        return True
    # Guard physical capacitors (C*) against matching active ICs via noisy description/footprint.
    return bool(
        ref_class == "C"
        and entry.get("category") in _ACTIVE_IC_CATEGORIES
        and match_field not in {"mpn"}
    )


def _confidence_for(match_field: str, is_exact_alias: bool, is_datasheet_verified: bool) -> str:
    if match_field in {"mpn", "attr_mpn", "value", "name"}:
        if is_datasheet_verified:
            return "high"
        return "high" if is_exact_alias else "medium"
    if match_field == "description":
        return "medium" if is_datasheet_verified else "low"
    return "low"


def _build_match(
    compiled: _CompiledEntry,
    matched_text: str,
    match_field: str,
    is_exact_alias: bool,
) -> ComponentSpecMatch:
    entry = compiled.entry
    return ComponentSpecMatch(
        entry_id=str(entry["id"]),
        canonical_name=str(entry["part_family"]),
        family=str(entry["part_family"]),
        manufacturer=str(entry.get("manufacturer", "")),
        category=str(entry["category"]),
        roles=tuple(str(r) for r in entry.get("roles", ())),
        topology=entry.get("topology"),
        params=dict(entry.get("electrical") or {}),
        thermal=dict(entry.get("thermal") or {}),
        notes=str(entry.get("notes", "")),
        datasheet_ref=str(entry.get("datasheet_ref", "")),
        source_url=str(entry.get("source_url", "")),
        verification_level=str(entry.get("verification_level", "datasheet_verified")),
        matched_pattern=str(entry["mpn_regex"]),
        matched_text=matched_text,
        match_field=match_field,
        confidence=_confidence_for(match_field, is_exact_alias, compiled.is_datasheet_verified),
    )


@lru_cache(maxsize=4096)
def _match_catalog_fields(
    ref_class: str,
    mpn: str,
    attr_mpn: str,
    value: str,
    name: str,
    desc: str,
    footprint: str,
) -> ComponentSpecMatch | None:
    candidates: tuple[tuple[str, str], ...] = (
        ("mpn", mpn),
        ("attr_mpn", attr_mpn),
        ("value", value),
        ("name", name),
        ("description", desc),
        ("footprint", footprint),
    )

    compiled_entries, alias_index = _compiled_catalog()

    for field_name, raw_text in candidates:
        if not raw_text:
            continue
        norm = _norm_token(raw_text)

        # 1. Fast O(1) exact alias match on full field value.
        exact = alias_index.get(norm)
        if exact is not None and not _should_reject_by_ref_class(
            ref_class, exact.entry, raw_text, field_name
        ):
            return _build_match(exact, raw_text, field_name, is_exact_alias=True)

        # 2. Compiled regex scan with specificity ranking.
        best_score: tuple[int, int, int, int, str] | None = None
        best_tuple: tuple[_CompiledEntry, str, bool] | None = None
        for item in compiled_entries:
            m = item.regex.search(raw_text)
            if not m:
                continue
            matched_text = m.group(0)
            if _should_reject_by_ref_class(ref_class, item.entry, matched_text, field_name):
                continue
            is_alias_token = _norm_token(matched_text) in item.aliases_upper
            score = (
                1 if is_alias_token else 0,
                len(matched_text),
                item.literal_specificity,
                1 if item.is_datasheet_verified else 0,
                item.entry["id"],
            )
            if best_score is None or score > best_score:
                best_score = score
                best_tuple = (item, matched_text, is_alias_token)

        if best_tuple is not None:
            return _build_match(best_tuple[0], best_tuple[1], field_name, best_tuple[2])

    return None


def match_component_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Match a board component against the datasheet-verified calibration catalog.

    Fields are searched in priority order (``mpn`` -> attribute MPN -> ``value`` ->
    ``name`` -> ``description`` -> ``footprint``). Within a field, exact aliases and
    higher-specificity MPN patterns take precedence over broader prefixes.
    """
    refdes, value, mpn, name, footprint, description, attributes = _unpack_component_args(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    attr_mpn, attr_desc = _extract_attr_fields(attributes)
    desc_combined = " ".join(p for p in (description, attr_desc) if p and str(p).strip())

    cached = _match_catalog_fields(
        _refdes_class(str(refdes or "")),
        str(mpn or "").strip(),
        attr_mpn.strip(),
        str(value or "").strip(),
        str(name or "").strip(),
        desc_combined.strip(),
        str(footprint or "").strip(),
    )
    if cached is None:
        return None
    return replace(cached, params=dict(cached.params), thermal=dict(cached.thermal))


def lookup_regulator_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is a regulator / power source IC."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if spec.category in _REGULATOR_CATEGORIES or "source" in spec.roles:
        return spec
    return None


def lookup_load_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is an electrical load IC."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if "load" in spec.roles or spec.category in _LOAD_CATEGORIES:
        return spec
    return None


def lookup_aggressor_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is a noise/switching aggressor."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if (
        "aggressor" in spec.roles
        or "clock" in spec.roles
        or spec.category in _AGGRESSOR_CATEGORIES
    ):
        return spec
    return None


def lookup_victim_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is a sensitive noise victim."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if "victim" in spec.roles or spec.category in _VICTIM_CATEGORIES:
        return spec
    return None


def lookup_passive_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is a passive/magnetic/decoupling part."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if (
        spec.category in _PASSIVE_CATEGORIES
        or "decoupling" in spec.roles
        or "series_link" in spec.roles
    ):
        return spec
    return None


def lookup_esd_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part is an ESD/TVS/fuse protection part."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None:
        return None
    if spec.category in _ESD_CATEGORIES or "protection" in spec.roles:
        return spec
    return None


def lookup_thermal_spec(
    refdes: str = "",
    value: str = "",
    mpn: str = "",
    name: str = "",
    footprint: str = "",
    description: str = "",
    attributes: Mapping[str, Any] | None = None,
    *,
    component: Any = None,
) -> ComponentSpecMatch | None:
    """Return a ``ComponentSpecMatch`` if the matched part carries datasheet thermal metadata."""
    spec = match_component_spec(
        refdes=refdes,
        value=value,
        mpn=mpn,
        name=name,
        footprint=footprint,
        description=description,
        attributes=attributes,
        component=component,
    )
    if spec is None or not spec.thermal:
        return None
    if (
        spec.thermal.get("theta_ja_c_per_w") is not None
        or spec.thermal.get("tj_max_c") is not None
        or spec.thermal.get("packages")
    ):
        return spec
    return None
