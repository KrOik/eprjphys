"""Declarative placement/routing review (R001-R104) and electrical intent (I001-I008).

Algorithms are adapted from ``easyeda/easyeda-eprj3-skill`` (MIT): ``scripts/lib/layout-review.js``
for ``pcb.review`` and ``scripts/lib/intent.js`` for ``expect``. This module is a deterministic
solver. It depends only on ``eprjphys.core``, ``shapely`` and the stdlib. It never imports
``adapters``.

Inputs come in two forms, and :func:`normalize_design_json` handles both:

* An official ``design.json``. Its ``pcb.review`` block uses ``Mil`` fields, its ``pcb.place``
  frame is in mil, and it also carries ``pcb.mode``, ``pcb.rules``, ``expect``, ``powers``,
  ``nets`` and ``parts[]``. Each part has ``id``, ``pins``, ``polarity``, ``role``, ``symbol``,
  ``ic``, ``pinoutSource``, ``roles``, ``pinRoles`` and ``requiredRoles``.
* An ``eprjphys.yaml``-style snake_case dict. It has ``placement_review``, ``design_intent`` and
  ``dfm_rules``, either at the top level or under ``constraints``. Its fields include
  ``tolerance_mm``, ``max_distance_mm``, ``max_inset_mm``, ``length_groups`` and
  ``pair_max_skew_mm``. Fields without a unit are read as millimetres.

The normalised review is in millimetres. Lengths come from ``BoardGeometry.traces``, which is all
routed copper including client-routed tracks. Netlist and pad data come from ``BoardGeometry.pads``
and ``components`` and an optional schematic netlist. The design's own ``parts[].pins`` are the
fallback when neither of those is available.

Iron rule: a review entry with no explicit tolerance or limit (``toleranceMil``, ``tolerance_mm``,
``maxDistanceMil`` and so on) is written to ``skipped[]`` with a reason. It is never passed. Intent
checks keep the reference's documented defaults, such as the divider ``tol``/``vtol`` of 0.05, and
report the tolerance source in the finding metrics.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from shapely import affinity
from shapely.geometry import MultiPoint, Point, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.engineering_values import parse_engineering_value
from eprjphys.core.gate_findings import GateReport, not_runnable_report
from eprjphys.core.ir import BoardGeometry, Component, Pad
from eprjphys.core.net_classification import (
    guess_voltage_from_net_name,
    is_config_or_control_net,
    is_ground_net,
    is_polar_power_bus_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
    split_compound_net_segments,
)
from eprjphys.core.pcb_geometry import pad_copper_polygon
from eprjphys.core.schematic_ir import SchematicLayoutSnapshot
from eprjphys.core.units import MIL_TO_MM

GATE_NAME = "assertions"

SCOPE_NOTE: str = (
    "Placement: declared placement intents are reviewed against the resolved board geometry; "
    "this is not a placement engine and does not prove routability. Routing: declared pair and "
    "length intents are reviewed against routed copper; equal length is not a differential-pair, "
    "impedance, coupling or return-path qualification. Run 'eprjphys signal impedance' and "
    "'eprjphys signal ground-noise' for electromagnetic review. Intent: netlist-level expectations "
    "only (polarity, decoupling presence, pair balance, value range, divider ratio, pinout "
    "source, role binding)."
)

_EPS = 1e-9
_FIXED_EXACT_MM = 1e-3 * MIL_TO_MM
_DIVIDER_DEFAULT_TOL = 0.05
_DIVIDER_DEFAULT_VTOL = 0.05
_I007_MIN_PINS = 8
_GPIO_PIN_RE = re.compile(r"(GPIO|P[A-F][0-9]+)", re.I)
_MPN_VALUE_RE = re.compile(r"^[A-Z]{1,5}-?[0-9][0-9A-Z\-]*$", re.I)
_CAP_REF_RE = re.compile(r"^C", re.I)
_RAIL_VOLT_RE = re.compile(r"^\s*\+?(\d+)V(\d+)\b", re.I)
_LEAD_VOLT_RE = re.compile(r"^\s*\+?(\d+(?:\.\d+)?)")
_POWER_CONTROL_SIGNAL_RE = re.compile(
    r"(?:^|[_/-])(?:EN|ENABLE|ENB|PWREN|DET|SENSE|SEN|PG|PGOOD|POK|FAULT|NFAULT|"
    r"OC|OCB|OVCUR|FLAG|RST|RESET|STAT|CHRG|STDBY|BOOT|BST|SW|LX|PH|FB|ADJ|COMP|"
    r"SS|ILIM|UVLO|OVLO|ISET|TRIM)\d*#?$",
    re.I,
)
_NEGATIVE_RAIL_RE = re.compile(
    r"(?:^\s*-"
    r"|(?:^|[_/.-])(?:[ADPS]?V(?:EE|SS)|V_?NEG|NEG|MINUS)(?:$|[_/.\d-])"
    r"|-$)",
    re.I,
)
_EDGES = ("left", "right", "top", "bottom")

BBox = tuple[float, float, float, float]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _first(entry: Mapping[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        if key in entry and entry[key] is not None:
            return entry[key]
    return None


def _length_mm(
    entry: Mapping[str, Any],
    mm_keys: Iterable[str],
    mil_keys: Iterable[str],
    bare_keys: Iterable[str] = (),
    *,
    bare_unit_mm: float = 1.0,
) -> float | None:
    """Read a length from ``*_mm`` keys, then ``*Mil`` keys, then unit-less keys (scaled)."""
    for key in mm_keys:
        val = _num(entry.get(key))
        if val is not None:
            return val
    for key in mil_keys:
        val = _num(entry.get(key))
        if val is not None:
            return val * MIL_TO_MM
    for key in bare_keys:
        val = _num(entry.get(key))
        if val is not None:
            return val * bare_unit_mm
    return None


def _as_mapping(val: Any) -> dict[str, Any]:
    return dict(val) if isinstance(val, Mapping) else {}


def _as_list(val: Any) -> list[Any]:
    if isinstance(val, (list, tuple)):
        return list(val)
    return []


def _str_list(val: Any) -> list[str]:
    if isinstance(val, str):
        val = [v for v in re.split(r"[,\s]+", val) if v]
    return [str(v).strip() for v in _as_list(val) if str(v).strip()]


def _part_ref(part: Mapping[str, Any]) -> str:
    return str(_first(part, ("id", "ref", "refdes", "designator")) or "").strip()


def _norm_pins(raw: Any) -> dict[str, str]:
    """``{"1": "VCC"}`` or ``["1:VCC", ...]`` -> ``{pin: net}`` (empty nets dropped)."""
    out: dict[str, str] = {}
    if isinstance(raw, Mapping):
        for pin, net in raw.items():
            if net not in (None, ""):
                out[str(pin).strip()] = str(net).strip()
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, str) and ":" in item:
                pin, net = item.split(":", 1)
                if net.strip():
                    out[pin.strip()] = net.strip()
    return out


def _angle_diff_deg(a: float, b: float) -> float:
    d = (float(a) - float(b) + 180.0) % 360.0 - 180.0
    return abs(d)


def _fmt(v: float) -> str:
    return f"{v:.3f}"


def _mil(v_mm: float) -> float:
    return v_mm / MIL_TO_MM


# ---------------------------------------------------------------------------
# Normalisation (design.json + eprjphys.yaml)
# ---------------------------------------------------------------------------


def _normalize_review(raw: Mapping[str, Any], *, bare_unit_mm: float) -> dict[str, Any]:
    """Canonicalise a ``pcb.review`` / ``placement_review`` block into mm snake_case."""
    out: dict[str, Any] = {
        "rows": [],
        "fixed": [],
        "services": [],
        "edges": [],
        "length_groups": [],
        "pairs": [],
    }
    tol_mm_keys = ("tolerance_mm", "toleranceMm")
    tol_mil_keys = ("toleranceMil", "tolerance_mil")

    for idx, entry in enumerate(_as_list(raw.get("rows"))):
        if not isinstance(entry, Mapping):
            out["rows"].append({"name": f"rows[{idx}]", "refs": [], "axis": "", "malformed": True})
            continue
        out["rows"].append(
            {
                "name": str(entry.get("name") or f"rows[{idx}]"),
                "refs": _str_list(_first(entry, ("refs", "components", "parts"))),
                "axis": str(entry.get("axis") or "").strip().lower(),
                "tolerance_mm": _length_mm(entry, tol_mm_keys, tol_mil_keys),
                "pitch_mm": _length_mm(entry, ("pitch_mm", "pitchMm"), ("pitchMil", "pitch_mil")),
            }
        )

    global_fixed_tol = _length_mm(
        raw,
        ("fixed_tolerance_mm", "fixedToleranceMm"),
        ("fixedToleranceMil", "fixed_tolerance_mil"),
    )
    global_angle_tol = _num(_first(raw, ("fixed_angle_tolerance_deg", "fixedAngleToleranceDeg")))
    raw_fixed = raw.get("fixed")
    fixed_items: list[tuple[str, Any]] = []
    if isinstance(raw_fixed, Mapping):
        fixed_items = [(str(k), v) for k, v in raw_fixed.items()]
    else:
        for item in _as_list(raw_fixed):
            if isinstance(item, Mapping):
                fixed_items.append((str(_first(item, ("ref", "refdes", "id")) or ""), item))
            else:
                fixed_items.append(("", item))
    for ref, val in fixed_items:
        fx: dict[str, Any] = {
            "ref": ref.strip(),
            "x_mm": None,
            "y_mm": None,
            "angle_deg": None,
            "tolerance_mm": global_fixed_tol,
            "angle_tolerance_deg": global_angle_tol,
        }
        pose: Any = None
        pose_scale = bare_unit_mm
        if isinstance(val, (list, tuple)):
            pose = val
        elif isinstance(val, Mapping):
            tol = _length_mm(val, tol_mm_keys, tol_mil_keys)
            if tol is not None:
                fx["tolerance_mm"] = tol
            ang_tol = _num(_first(val, ("angle_tolerance_deg", "angleToleranceDeg")))
            if ang_tol is not None:
                fx["angle_tolerance_deg"] = ang_tol
            if _first(val, ("poseMil", "pose_mil", "atMil")) is not None:
                pose, pose_scale = _first(val, ("poseMil", "pose_mil", "atMil")), MIL_TO_MM
            elif _first(val, ("pose_mm", "poseMm", "at_mm")) is not None:
                pose, pose_scale = _first(val, ("pose_mm", "poseMm", "at_mm")), 1.0
            elif _first(val, ("pose", "at", "pos")) is not None:
                pose = _first(val, ("pose", "at", "pos"))
                unit = str(val.get("unit") or "").strip().lower()
                if unit in ("mil", "mm"):
                    pose_scale = MIL_TO_MM if unit == "mil" else 1.0
            else:
                fx["x_mm"] = _length_mm(val, ("x_mm", "xMm"), ("xMil", "x_mil"))
                fx["y_mm"] = _length_mm(val, ("y_mm", "yMm"), ("yMil", "y_mil"))
                fx["angle_deg"] = _num(_first(val, ("angle_deg", "angle", "rotation")))
            if pose is not None and _num(_first(val, ("angle_deg", "angle"))) is not None:
                fx["angle_deg"] = _num(_first(val, ("angle_deg", "angle")))
        if isinstance(pose, (list, tuple)):
            if len(pose) >= 2 and _num(pose[0]) is not None and _num(pose[1]) is not None:
                fx["x_mm"] = float(pose[0]) * pose_scale
                fx["y_mm"] = float(pose[1]) * pose_scale
            if len(pose) >= 3 and fx["angle_deg"] is None:
                fx["angle_deg"] = _num(pose[2])
        out["fixed"].append(fx)

    for idx, entry in enumerate(_as_list(raw.get("services"))):
        if not isinstance(entry, Mapping):
            continue
        out["services"].append(
            {
                "from": str(_first(entry, ("from", "part", "source", "a")) or "").strip(),
                "to": str(_first(entry, ("to", "service", "target", "b")) or "").strip(),
                "name": str(entry.get("name") or ""),
                "max_distance_mm": _length_mm(
                    entry,
                    ("max_distance_mm", "maxDistanceMm", "max_mm"),
                    ("maxDistanceMil", "max_distance_mil", "maxMil"),
                ),
                "index": idx,
            }
        )

    for entry in _as_list(raw.get("edges")):
        if not isinstance(entry, Mapping):
            continue
        refs = _str_list(entry.get("refs")) or _str_list(
            [_first(entry, ("ref", "refdes", "component")) or ""]
        )
        for ref in refs or [""]:
            out["edges"].append(
                {
                    "ref": ref,
                    "edge": str(_first(entry, ("edge", "side")) or "").strip().lower(),
                    "max_inset_mm": _length_mm(
                        entry,
                        ("max_inset_mm", "maxInsetMm"),
                        ("maxInsetMil", "max_inset_mil"),
                    ),
                }
            )

    groups = _first(raw, ("length_groups", "lengthGroups"))
    for idx, entry in enumerate(_as_list(groups)):
        if not isinstance(entry, Mapping):
            continue
        out["length_groups"].append(
            {
                "name": str(entry.get("name") or f"length_groups[{idx}]"),
                "nets": _str_list(entry.get("nets")),
                "tolerance_mm": _length_mm(entry, tol_mm_keys, tol_mil_keys),
            }
        )

    out["pair_max_skew_mm"] = _length_mm(
        raw, ("pair_max_skew_mm", "pairMaxSkewMm"), ("pairMaxSkewMil", "pair_max_skew_mil")
    )
    out["pairs"] = _normalize_pairs(_first(raw, ("pairs", "diff_pairs", "diffPairs")))
    mode = str(raw.get("mode") or "").strip().lower()
    if mode:
        out["mode"] = mode
    return out


def _normalize_pairs(raw: Any) -> list[list[str]]:
    pairs: list[list[str]] = []
    for entry in _as_list(raw):
        if isinstance(entry, (list, tuple)):
            pairs.append([str(n).strip() for n in entry])
        elif isinstance(entry, Mapping):
            nets = entry.get("nets")
            if isinstance(nets, (list, tuple)):
                pairs.append([str(n).strip() for n in nets])
            else:
                p = str(_first(entry, ("p", "pos", "plus")) or "").strip()
                n = str(_first(entry, ("n", "neg", "minus")) or "").strip()
                pairs.append([p, n])
    return pairs


def _new_part(ref: str) -> dict[str, Any]:
    return {"ref": ref}


def _normalize_part(part: Mapping[str, Any]) -> dict[str, Any]:
    ref = _part_ref(part)
    out: dict[str, Any] = _new_part(ref)
    pins = _norm_pins(part.get("pins"))
    if pins:
        out["pins"] = pins
    if part.get("value") is not None:
        out["value"] = str(part.get("value"))
    polarity = _normalize_polarity(part.get("polarity"))
    if polarity:
        out["polarity"] = polarity
    if part.get("role"):
        out["role"] = str(part.get("role")).strip().lower()
    symbol = part.get("symbol")
    if isinstance(symbol, Mapping) and isinstance(symbol.get("pins"), (list, tuple)):
        out["symbol_pins"] = [_symbol_pin_name(p) for p in symbol["pins"]]
    elif isinstance(part.get("symbol_pins"), (list, tuple)):
        out["symbol_pins"] = [str(p) for p in part["symbol_pins"]]
    if part.get("ic"):
        out["ic"] = True
    src = _first(part, ("pinoutSource", "pinout_source"))
    if src:
        out["pinout_source"] = str(src)
    roles = _first(part, ("roles",))
    if isinstance(roles, Mapping):
        out["roles"] = {str(k): str(v) for k, v in roles.items() if v is not None}
    pin_roles = _first(part, ("pinRoles", "pin_roles"))
    if isinstance(pin_roles, Mapping):
        out["pin_roles"] = {
            str(k): [str(p) for p in (v if isinstance(v, (list, tuple)) else [v])]
            for k, v in pin_roles.items()
        }
    required = _first(part, ("requiredRoles", "required_roles"))
    if required is not None:
        out["required_roles"] = _str_list(required)
    return out


def _symbol_pin_name(pin: Any) -> str:
    if isinstance(pin, Mapping):
        return str(pin.get("name") or "")
    text = str(pin)
    return text.split(":", 1)[1] if ":" in text else text


def _normalize_polarity(raw: Any) -> dict[str, str]:
    """``{"1": "+", "2": "-"}`` (reference) or ``{"plus": "1"}`` / ``"1"`` (yaml)."""
    if isinstance(raw, Mapping):
        out = {str(k): str(v).strip() for k, v in raw.items() if str(v).strip() in ("+", "-")}
        if out:
            return out
        plus = _first(raw, ("plus", "positive", "anode", "plus_pin", "pin"))
        minus = _first(raw, ("minus", "negative", "cathode", "minus_pin"))
        res: dict[str, str] = {}
        if plus is not None:
            res[str(plus).strip()] = "+"
        if minus is not None:
            res[str(minus).strip()] = "-"
        return res
    if isinstance(raw, (str, int)) and not isinstance(raw, bool) and str(raw).strip():
        return {str(raw).strip(): "+"}
    return {}


def _merge_part(parts: dict[str, dict[str, Any]], new: dict[str, Any]) -> None:
    ref = new.get("ref", "")
    if not ref:
        return
    cur = parts.setdefault(ref, _new_part(ref))
    for key, val in new.items():
        if isinstance(val, dict) and isinstance(cur.get(key), dict):
            cur[key] = {**cur[key], **val}
        else:
            cur[key] = val


def _normalize_intent(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalise ``expect`` + ``powers``/``parts`` or a yaml ``design_intent`` block."""
    expect = _as_mapping(raw.get("expect"))
    src: dict[str, Any] = {**raw, **expect}
    out: dict[str, Any] = {}

    powers: dict[str, str] = {}
    raw_powers = src.get("powers")
    if isinstance(raw_powers, Mapping):
        for net, kind in raw_powers.items():
            k = str(kind).strip().lower() if not isinstance(kind, Mapping) else ""
            if isinstance(kind, Mapping):
                k = str(kind.get("power") or kind.get("kind") or "").strip().lower()
            if k in ("up", "down"):
                powers[str(net)] = k
    else:
        for item in _as_list(raw_powers):
            if isinstance(item, str) and item.strip():
                powers[item.strip()] = "up"
            elif isinstance(item, Mapping):
                net = str(_first(item, ("net", "name")) or "").strip()
                if net:
                    k = str(item.get("power") or item.get("kind") or "up").strip().lower()
                    powers[net] = "down" if k == "down" else "up"
    for key in ("ground_nets", "groundNets", "grounds"):
        for net in _str_list(src.get(key)):
            powers[net] = "down"
    for net, info in _as_mapping(src.get("nets")).items():
        if isinstance(info, Mapping) and str(info.get("power") or "").lower() in ("up", "down"):
            powers[str(net)] = str(info["power"]).lower()
    if powers:
        out["powers"] = dict(sorted(powers.items()))

    parts: dict[str, dict[str, Any]] = {}
    raw_parts = src.get("parts")
    if isinstance(raw_parts, Mapping):
        raw_parts = [{"id": k, **_as_mapping(v)} for k, v in raw_parts.items()]
    for part in _as_list(raw_parts):
        if isinstance(part, Mapping):
            _merge_part(parts, _normalize_part(part))
    # yaml-style polarity list: [{ref, plus_pin | polarity, role}]
    for item in _as_list(src.get("polarity")):
        if not isinstance(item, Mapping):
            continue
        ref = _part_ref(item)
        pol = _normalize_polarity(item.get("polarity")) or _normalize_polarity(
            {"plus": _first(item, ("plus_pin", "positive_pin", "anode_pin", "plus")) or "1"}
        )
        new: dict[str, Any] = {"ref": ref, "polarity": pol}
        if item.get("role"):
            new["role"] = str(item["role"]).strip().lower()
        _merge_part(parts, new)
    # yaml-style roles list: [{ref, roles: {...}, pin_roles: {...}, required_roles: [...]}]
    for item in _as_list(src.get("roles")):
        if isinstance(item, Mapping):
            norm = _normalize_part(item)
            _merge_part(
                parts,
                {
                    k: v
                    for k, v in norm.items()
                    if k in ("ref", "roles", "pin_roles", "required_roles")
                },
            )
    if parts:
        out["parts"] = [parts[k] for k in sorted(parts)]

    raw_dec = src.get("decoupling")
    if isinstance(raw_dec, bool):
        if raw_dec:
            out["decoupling"] = {"all_up": True, "nets": []}
    elif isinstance(raw_dec, Mapping) and ("all_up" in raw_dec or "nets" in raw_dec):
        out["decoupling"] = {
            "all_up": bool(raw_dec.get("all_up")),
            "nets": [dict(n) for n in _as_list(raw_dec.get("nets")) if isinstance(n, Mapping)],
        }
    elif raw_dec is not None:
        nets: list[dict[str, Any]] = []
        for item in _as_list(raw_dec) if not isinstance(raw_dec, str) else [raw_dec]:
            if isinstance(item, str) and item.strip():
                nets.append({"net": item.strip(), "min_caps": 1, "gnd": ""})
            elif isinstance(item, Mapping):
                net = str(_first(item, ("net", "rail")) or "").strip()
                if net:
                    min_caps = _num(_first(item, ("min_caps", "minCaps")))
                    nets.append(
                        {
                            "net": net,
                            "min_caps": max(1, int(min_caps or 1)),
                            "gnd": str(_first(item, ("gnd", "ground")) or "").strip(),
                        }
                    )
        out["decoupling"] = {"all_up": False, "nets": nets}

    pairs = _normalize_pairs(src.get("pairs"))
    if pairs:
        out["pairs"] = pairs

    raw_range = _first(src, ("value_range", "valueRange"))
    if isinstance(raw_range, Mapping):
        raw_range = [{"ref": k, **_as_mapping(v)} for k, v in raw_range.items()]
    ranges = []
    for item in _as_list(raw_range):
        if isinstance(item, Mapping):
            ranges.append(
                {
                    "ref": _part_ref(item),
                    "min": _first(item, ("min", "min_value")),
                    "max": _first(item, ("max", "max_value")),
                }
            )
    if ranges:
        out["value_range"] = ranges

    raw_div = _first(src, ("divider", "dividers"))
    if isinstance(raw_div, Mapping):
        raw_div = [raw_div]
    dividers = []
    for item in _as_list(raw_div):
        if not isinstance(item, Mapping):
            continue
        vtol = _num(_first(item, ("vtol", "vout_tol", "vtol_ratio")))
        if vtol is None:
            pct = _num(_first(item, ("vtol_pct", "tolerance_pct", "tolerancePct")))
            vtol = None if pct is None else pct / 100.0
        dividers.append(
            {
                "top": str(_first(item, ("top", "rt", "r_top")) or "").strip(),
                "bottom": str(_first(item, ("bottom", "rb", "r_bottom")) or "").strip(),
                "input": str(_first(item, ("input", "in_net", "vin_net", "top_net")) or "").strip(),
                "output": str(
                    _first(item, ("output", "out_net", "mid_net", "fb_net")) or ""
                ).strip(),
                "ratio": _num(_first(item, ("ratio", "expected_ratio"))),
                "tol": _num(_first(item, ("tol", "tolerance", "ratio_tol"))),
                "vref": _num(_first(item, ("vref", "vref_v"))),
                "vout": _num(_first(item, ("vout", "vout_v", "target_vout"))),
                "vtol": vtol,
            }
        )
    if dividers:
        out["dividers"] = dividers
    mode = str(src.get("mode") or "").strip().lower()
    if mode:
        out["mode"] = mode
    return out


def _merge_normalized(base: dict[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, val in extra.items():
        if val is None or val == [] or val == {}:
            out.setdefault(key, val)
            continue
        cur = out.get(key)
        if key == "parts" and isinstance(cur, list):
            merged: dict[str, dict[str, Any]] = {p["ref"]: dict(p) for p in cur}
            for p in val:
                _merge_part(merged, dict(p))
            out[key] = [merged[k] for k in sorted(merged)]
        elif isinstance(cur, list) and isinstance(val, list):
            out[key] = cur + [v for v in val if v not in cur]
        elif isinstance(cur, dict) and isinstance(val, dict):
            out[key] = {**cur, **val}
        else:
            out[key] = val
    return out


def normalize_design_json(
    data: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    """Split an official ``design.json`` or an ``eprjphys.yaml``-style dict.

    Returns ``(review, intent, rules)``. ``review`` is the normalised ``pcb.review`` /
    ``placement_review`` block in mm. ``intent`` is the normalised ``expect`` / ``design_intent``
    block. ``rules`` is the raw ``pcb.rules`` / ``dfm_rules`` dict. ``review`` or ``intent`` is
    ``None`` when nothing was declared for it.
    """
    if not isinstance(data, Mapping):
        return None, None, {}
    constraints = _as_mapping(data.get("constraints"))
    pcb = _as_mapping(data.get("pcb"))
    mode = str(pcb.get("mode") or "").strip().lower()

    review: dict[str, Any] | None = None
    if isinstance(pcb.get("review"), Mapping):
        review = _normalize_review(pcb["review"], bare_unit_mm=MIL_TO_MM)
    for block in (data.get("placement_review"), constraints.get("placement_review")):
        if isinstance(block, Mapping):
            norm = _normalize_review(block, bare_unit_mm=1.0)
            review = norm if review is None else _merge_normalized(review, norm)

    intent: dict[str, Any] | None = None
    official_keys = ("expect", "powers", "parts", "nets", "ground_nets", "groundNets")
    if any(k in data for k in official_keys):
        official = {k: data[k] for k in official_keys if k in data}
        intent = _normalize_intent(official)
    for block in (data.get("design_intent"), constraints.get("design_intent")):
        if isinstance(block, Mapping):
            norm = _normalize_intent(block)
            intent = norm if intent is None else _merge_normalized(intent, norm)

    if mode:
        if review is not None:
            review["mode"] = mode
        if intent is not None:
            intent["mode"] = mode
    if review is not None and intent is not None and intent.get("pairs"):
        review["pairs"] = review.get("pairs", []) + [
            p for p in intent["pairs"] if p not in review.get("pairs", [])
        ]
    if intent is not None and not any(v for k, v in intent.items() if k != "mode"):
        intent = None

    rules: dict[str, Any] = {}
    for block in (pcb.get("rules"), data.get("dfm_rules"), constraints.get("dfm_rules")):
        if isinstance(block, Mapping):
            rules.update(block)
    return review, intent, rules


# ---------------------------------------------------------------------------
# Board geometry index
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _BoardIndex:
    board: BoardGeometry
    comps: dict[str, Component] = field(default_factory=dict)
    pads: dict[str, list[Pad]] = field(default_factory=dict)
    nets: set[str] = field(default_factory=set)
    _lengths: dict[str, float] = field(default_factory=dict)

    @classmethod
    def build(cls, board: BoardGeometry) -> _BoardIndex:
        idx = cls(board)
        idx.comps = {c.refdes: c for c in board.components if c.refdes}
        for pad in board.pads:
            if pad.refdes:
                idx.pads.setdefault(pad.refdes, []).append(pad)
        idx.nets = set(board.nets)
        idx.nets.update(p.net for p in board.pads if p.net)
        idx.nets.update(t.net for t in board.traces if t.net)
        idx.nets.update(v.net for v in board.vias if v.net)
        idx.nets.update(p.net for p in board.polygons if p.net)
        for t in board.traces:
            if t.net:
                idx._lengths[t.net] = idx._lengths.get(t.net, 0.0) + math.hypot(
                    t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1]
                )
        return idx

    def length_mm(self, net: str) -> float:
        return self._lengths.get(net, 0.0)

    def pad_geom(self, pad: Pad) -> BaseGeometry:
        comp = self.comps.get(pad.refdes)
        angle = comp.angle_deg if comp is not None else 0.0
        geom = pad_copper_polygon(pad, fallback_angle_deg=angle, allow_placeholder=True)
        if geom is not None:
            return geom
        if pad.width_mm <= 0.0 or pad.height_mm <= 0.0:
            return Point(pad.x_mm, pad.y_mm)
        hw, hh = 0.5 * pad.width_mm, 0.5 * pad.height_mm
        rect = box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
        if abs(angle) > 1e-9:
            rect = affinity.rotate(rect, angle, origin=(pad.x_mm, pad.y_mm))
        return rect

    def body_bbox(self, ref: str) -> BBox | None:
        comp = self.comps.get(ref)
        if comp is None:
            return None
        pts: list[tuple[float, float]] = []
        for pad in self.pads.get(ref, []):
            if pad.is_placeholder:
                return None  # an incomplete extent cannot establish alignment or edge inset
            b = self.pad_geom(pad).bounds
            pts.extend(((b[0], b[1]), (b[2], b[3])))
        for g in comp.footprint_graphics:
            for path in g.paths_mm:
                pts.extend(path)
        if not pts:
            return (comp.x_mm, comp.y_mm, comp.x_mm, comp.y_mm)
        b = MultiPoint(pts).bounds
        return (b[0], b[1], b[2], b[3])

    def resolve_service(self, token: str) -> tuple[list[Pad] | None, str]:
        tok = token.strip()
        if not tok:
            return None, "empty reference"
        if tok in self.comps:
            ref, pin = tok, ""
        elif "." in tok:
            ref, pin = (s.strip() for s in tok.rsplit(".", 1))
        else:
            ref, pin = tok, ""
        if ref not in self.comps:
            return None, f"unknown reference '{ref}'"
        pads = self.pads.get(ref, [])
        if pin:
            pads = [p for p in pads if str(p.pin).strip() == pin]
            if not pads:
                return None, f"'{ref}' has no pad '{pin}'"
        if not pads:
            return None, f"'{ref}' has no pads on the board"
        if any(p.is_placeholder for p in pads):
            return None, f"'{tok}' has unresolved pad geometry"
        return pads, ""


# ---------------------------------------------------------------------------
# R001-R006, R101-R104
# ---------------------------------------------------------------------------


def _review_rows(rep: GateReport, idx: _BoardIndex, rows: list[dict[str, Any]]) -> int:
    checked = 0
    for row in rows:
        name, refs, axis = row["name"], row["refs"], row.get("axis", "")
        if row.get("malformed") or len(refs) < 2 or axis not in ("x", "y"):
            rep.error(
                "R005",
                f'row "{name}": rows[] needs at least two refs and axis "x" or "y".',
                fix="Fix the rows declaration in pcb.review.",
                refdes=tuple(refs),
            )
            continue
        tol = row.get("tolerance_mm")
        if tol is None or tol < 0:
            rep.skip(
                f"R001 row {name}",
                f'row "{name}": no explicit toleranceMil / tolerance_mm; baseline not judged.',
            )
            continue
        bodies = {r: idx.body_bbox(r) for r in refs}
        missing = [r for r in refs if bodies[r] is None]
        if missing:
            rep.error(
                "R005",
                f'row "{name}": no resolved body for {", ".join(missing)}.',
                fix="Check the refs against the board placement.",
                refdes=tuple(missing),
            )
            continue
        centres: list[tuple[str, float, float]] = []
        for ref in refs:
            b = bodies[ref]
            assert b is not None
            centres.append((ref, 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])))
        cross = [c[2] if axis == "x" else c[1] for c in centres]
        cross_axis = "y" if axis == "x" else "x"
        span = max(cross) - min(cross)
        checked += 1
        if span > tol + _EPS:
            rep.error(
                "R001",
                f'row "{name}": members span {_fmt(span)} mm on the {cross_axis} axis '
                f"(tolerance {_fmt(tol)} mm).",
                fix=(
                    f"Align the row so the members span at most {_fmt(tol)} mm on the "
                    f"{cross_axis} axis."
                ),
                refdes=tuple(refs),
                metrics={"span_mm": span, "tolerance_mm": tol, "span_mil": _mil(span)},
            )
        pitch = row.get("pitch_mm")
        if pitch is None:
            continue
        checked += 1
        along = [c[1] if axis == "x" else c[2] for c in centres]
        for i in range(len(refs) - 1):
            gap = along[i + 1] - along[i]
            if abs(gap - pitch) > tol + _EPS:
                rep.error(
                    "R006",
                    f'row "{name}": {refs[i]}->{refs[i + 1]} pitch is {_fmt(gap)} mm, '
                    f"declared {_fmt(pitch)} mm (tolerance {_fmt(tol)} mm).",
                    fix=f"Space {refs[i + 1]} {_fmt(pitch)} mm from {refs[i]} along {axis}.",
                    refdes=(refs[i], refs[i + 1]),
                    metrics={"pitch_mm": gap, "declared_mm": pitch, "tolerance_mm": tol},
                )
    return checked


def _review_fixed(rep: GateReport, idx: _BoardIndex, fixed: list[dict[str, Any]]) -> int:
    checked = 0
    for fx in fixed:
        ref = fx.get("ref", "")
        if not ref or fx.get("x_mm") is None or fx.get("y_mm") is None:
            rep.error(
                "R005",
                f"fixed: {ref or '(missing ref)'} needs a pose of [x, y, angle].",
                fix="Declare fixed as {REF: [x, y, angle]}.",
                refdes=(ref,) if ref else (),
            )
            continue
        tol = fx.get("tolerance_mm")
        if tol is None or tol < 0:
            rep.skip(
                f"R002 fixed {ref}",
                f"fixed {ref}: no explicit toleranceMil / tolerance_mm; pose not judged.",
            )
            continue
        comp = idx.comps.get(ref)
        if comp is None:
            rep.error(
                "R005",
                f"fixed: unknown reference {ref}.",
                fix="Check the ref against the board placement.",
                refdes=(ref,),
            )
            continue
        checked += 1
        tx, ty = float(fx["x_mm"]), float(fx["y_mm"])
        dist = math.hypot(comp.x_mm - tx, comp.y_mm - ty)
        limit = max(tol, _FIXED_EXACT_MM)
        if dist > limit + _EPS:
            rep.error(
                "R002",
                f"fixed: {ref} is at [{_fmt(comp.x_mm)}, {_fmt(comp.y_mm)}] mm but declared "
                f"[{_fmt(tx)}, {_fmt(ty)}] mm ({_fmt(dist)} mm off, tolerance {_fmt(tol)} mm).",
                fix=f"Move {ref} back to [{_fmt(tx)}, {_fmt(ty)}] mm.",
                refdes=(ref,),
                at_mm=(comp.x_mm, comp.y_mm),
                metrics={"offset_mm": dist, "tolerance_mm": tol},
            )
        ang = fx.get("angle_deg")
        if ang is None:
            continue
        ang_tol = fx.get("angle_tolerance_deg")
        if ang_tol is None or ang_tol < 0:
            rep.skip(
                f"R002 fixed {ref} angle",
                f"fixed {ref}: no explicit angleToleranceDeg; rotation not judged.",
            )
            continue
        diff = _angle_diff_deg(comp.angle_deg, ang)
        if diff > max(ang_tol, 1e-3) + _EPS:
            rep.error(
                "R002",
                f"fixed: {ref} is rotated {comp.angle_deg:.2f} deg but declared {ang:.2f} deg "
                f"(tolerance {ang_tol:.2f} deg).",
                fix=f"Rotate {ref} to {ang:.2f} deg.",
                refdes=(ref,),
                at_mm=(comp.x_mm, comp.y_mm),
                metrics={"angle_error_deg": diff, "tolerance_deg": ang_tol},
            )
    return checked


def _review_services(rep: GateReport, idx: _BoardIndex, services: list[dict[str, Any]]) -> int:
    checked = 0
    for svc in services:
        a, b = svc["from"], svc["to"]
        limit = svc.get("max_distance_mm")
        if limit is None or limit < 0:
            rep.skip(
                f"R003 service {a}->{b}",
                f"service {a}->{b}: no explicit maxDistanceMil / max_distance_mm; not judged.",
            )
            continue
        pads_a, err_a = idx.resolve_service(a)
        pads_b, err_b = idx.resolve_service(b)
        if pads_a is None or pads_b is None:
            rep.error(
                "R005",
                f"services: cannot resolve {a}->{b} ({err_a or err_b}).",
                fix="Use 'REF' or 'REF.PAD' tokens that exist on the board.",
                refdes=tuple(t.split(".", 1)[0] for t in (a, b) if t),
            )
            continue
        checked += 1
        geoms_a = [idx.pad_geom(p) for p in pads_a]
        geoms_b = [idx.pad_geom(p) for p in pads_b]
        dist = min(ga.distance(gb) for ga in geoms_a for gb in geoms_b)
        if dist > limit + _EPS:
            rep.error(
                "R003",
                f"service {a}->{b}: pad edge distance {_fmt(dist)} mm exceeds "
                f"{_fmt(limit)} mm.",
                fix=f"Place {a} within {_fmt(limit)} mm (pad edge to pad edge) of {b}.",
                refdes=tuple(dict.fromkeys(t.split(".", 1)[0] for t in (a, b))),
                at_mm=(pads_a[0].x_mm, pads_a[0].y_mm),
                metrics={"distance_mm": dist, "max_distance_mm": limit},
            )
    return checked


def _review_edges(rep: GateReport, idx: _BoardIndex, edges: list[dict[str, Any]]) -> int:
    checked = 0
    board = idx.board
    outline = board.outline.exterior_mm if board.outline else ()
    for entry in edges:
        ref, edge, limit = entry["ref"], entry["edge"], entry.get("max_inset_mm")
        if limit is None or limit < 0:
            rep.skip(
                f"R004 edge {ref}@{edge or '?'}",
                f"edge {ref}: no explicit maxInsetMil / max_inset_mm; not judged.",
            )
            continue
        if edge not in _EDGES:
            rep.error(
                "R005",
                f"edges: {ref} has unknown edge '{edge}' (use left/right/top/bottom).",
                fix="Declare edge as left, right, top or bottom.",
                refdes=(ref,) if ref else (),
            )
            continue
        body = idx.body_bbox(ref)
        if body is None:
            rep.error(
                "R005",
                f"edges: no resolved body for {ref or '(missing ref)'}.",
                fix="Check the ref and footprint geometry against the board placement.",
                refdes=(ref,) if ref else (),
            )
            continue
        if len(outline) < 3:
            rep.skip(f"R004 edge {ref}@{edge}", "board outline missing; edge inset not judged.")
            continue
        xs = [p[0] for p in outline]
        ys = [p[1] for p in outline]
        insets = {
            "left": body[0] - min(xs),
            "right": max(xs) - body[2],
            "bottom": body[1] - min(ys),
            "top": max(ys) - body[3],
        }
        checked += 1
        inset = insets[edge]
        if inset > limit + _EPS:
            comp = idx.comps[ref]
            rep.error(
                "R004",
                f"edge {ref}: body is {_fmt(inset)} mm from the {edge} board edge "
                f"(max {_fmt(limit)} mm).",
                fix=f"Move {ref} to within {_fmt(limit)} mm of the {edge} edge.",
                refdes=(ref,),
                at_mm=(comp.x_mm, comp.y_mm),
                metrics={"inset_mm": inset, "max_inset_mm": limit, "inset_mil": _mil(inset)},
            )
    return checked


def _review_length_groups(
    rep: GateReport, idx: _BoardIndex, groups: list[dict[str, Any]], *, placed_only: bool
) -> int:
    checked = 0
    for grp in groups:
        name, nets = grp["name"], grp["nets"]
        if len(set(nets)) < 2 or len(set(nets)) != len(nets):
            rep.error(
                "R005",
                f'length group "{name}": lengthGroups[] needs at least two distinct nets.',
                fix="List two or more distinct nets in the length group.",
                nets=tuple(nets),
            )
            continue
        unknown = [n for n in nets if n not in idx.nets]
        if unknown:
            rep.error(
                "R005",
                f'length group "{name}": unknown net(s) {", ".join(unknown)}.',
                fix="Check the net names against the board netlist.",
                nets=tuple(unknown),
            )
            continue
        tol = grp.get("tolerance_mm")
        if tol is None or tol < 0:
            rep.skip(
                f"R102 length group {name}",
                f'length group "{name}": no explicit toleranceMil / tolerance_mm; not judged.',
            )
            continue
        lengths = {n: idx.length_mm(n) for n in nets}
        unrouted = [n for n, v in lengths.items() if v <= _EPS]
        if placed_only or unrouted:
            rep.warning(
                "R103",
                f'length group "{name}": no routed copper to measure'
                + (f" on {', '.join(unrouted)}." if unrouted else " (placed-only)."),
                fix="Route the group, then re-run the review.",
                nets=tuple(unrouted or nets),
            )
            continue
        checked += 1
        target = max(lengths.values())
        for net in nets:
            add = target - lengths[net]
            if add > tol + _EPS:
                rep.error(
                    "R102",
                    f'length group "{name}": {net} is {_fmt(add)} mm shorter than the group '
                    f"target {_fmt(target)} mm (tolerance {_fmt(tol)} mm).",
                    fix=f"Add {_fmt(add)} mm of length to {net}.",
                    nets=(net,),
                    metrics={"length_mm": lengths[net], "target_mm": target, "add_mm": add},
                )
    return checked


def _review_pairs(
    rep: GateReport,
    idx: _BoardIndex,
    pairs: list[list[str]],
    skew_limit: float | None,
    *,
    placed_only: bool,
) -> int:
    checked = 0
    for pair in pairs:
        if len(pair) != 2 or not all(pair) or pair[0] == pair[1]:
            rep.error(
                "R005",
                f"pair {'/'.join(pair)}: a pair needs two distinct nets.",
                fix="Declare pairs as [netA, netB].",
                nets=tuple(n for n in pair if n),
            )
            continue
        a, b = pair
        unknown = [n for n in pair if n not in idx.nets]
        if unknown:
            rep.error(
                "R005",
                f"pair {a}/{b}: unknown net(s) {', '.join(unknown)}.",
                fix="Check the net names against the board netlist.",
                nets=tuple(unknown),
            )
            continue
        if placed_only:
            rep.skip(f"R101 pair {a}/{b}", f"pair {a}/{b}: placed-only has no routed copper.")
            continue
        la, lb = idx.length_mm(a), idx.length_mm(b)
        if la <= _EPS or lb <= _EPS:
            rep.error(
                "R101",
                f"pair {a}/{b}: declared pair net has no routed copper "
                f"({a}={_fmt(la)} mm, {b}={_fmt(lb)} mm).",
                fix="Route both legs of the pair.",
                nets=(a, b),
            )
            continue
        if skew_limit is None or skew_limit < 0:
            rep.skip(
                f"R104 pair {a}/{b}",
                f"pair {a}/{b}: no explicit pairMaxSkewMil / pair_max_skew_mm; "
                "pair skew is NOT_VERIFIED.",
            )
            continue
        checked += 1
        skew = abs(la - lb)
        if skew > skew_limit + _EPS:
            rep.error(
                "R104",
                f"pair {a}/{b}: routed length skew {_fmt(skew)} mm exceeds "
                f"{_fmt(skew_limit)} mm.",
                fix=f"Length-match {a} and {b} to within {_fmt(skew_limit)} mm.",
                nets=(a, b),
                metrics={"skew_mm": skew, "max_skew_mm": skew_limit, "skew_mil": _mil(skew)},
            )
    return checked


def _run_review(
    rep: GateReport, board: BoardGeometry | None, review: Mapping[str, Any]
) -> int:
    if board is None:
        rep.skip("review", "no PCB board geometry was provided; pcb.review not judged.")
        return 0
    idx = _BoardIndex.build(board)
    placed_only = str(review.get("mode") or "") == "placed-only"
    checked = _review_rows(rep, idx, list(review.get("rows") or []))
    checked += _review_fixed(rep, idx, list(review.get("fixed") or []))
    checked += _review_services(rep, idx, list(review.get("services") or []))
    checked += _review_edges(rep, idx, list(review.get("edges") or []))
    checked += _review_length_groups(
        rep, idx, list(review.get("length_groups") or []), placed_only=placed_only
    )
    checked += _review_pairs(
        rep,
        idx,
        list(review.get("pairs") or []),
        review.get("pair_max_skew_mm"),
        placed_only=placed_only,
    )
    return checked


# ---------------------------------------------------------------------------
# I001-I008
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Circuit:
    pins: dict[str, dict[str, str]]
    values: dict[str, str]
    source: str

    def net_pin_count(self, net: str) -> int:
        return sum(1 for pins in self.pins.values() for n in pins.values() if n == net)


def _build_circuit(
    board: BoardGeometry | None,
    netlist: Any,
    parts: list[dict[str, Any]],
) -> _Circuit:
    """Layer the declared parts, then board pads, then the schematic netlist, per part."""
    pins: dict[str, dict[str, str]] = {}
    values: dict[str, str] = {}
    sources: list[str] = []
    declared = {p["ref"]: p for p in parts if p.get("ref")}
    for ref, p in declared.items():
        if p.get("pins"):
            pins[ref] = dict(p["pins"])
        if p.get("value") is not None:
            values[ref] = str(p["value"])
    if any(p.get("pins") for p in declared.values()):
        sources.append("design")
    if board is not None and board.pads:
        board_pins: dict[str, dict[str, str]] = {}
        for pad in board.pads:
            if pad.refdes and pad.pin:
                board_pins.setdefault(pad.refdes, {})[str(pad.pin)] = pad.net
        pins.update(board_pins)
        sources.append("board")
    if board is not None:
        for comp in board.components:
            if comp.refdes and comp.value:
                values[comp.refdes] = comp.value
    sch_pins: Mapping[str, Mapping[str, str]] | None = None
    if isinstance(netlist, SchematicLayoutSnapshot):
        sch_pins = netlist.netlist()
        for sym in netlist.symbols:
            if sym.refdes and sym.value:
                values[sym.refdes] = sym.value
    elif isinstance(netlist, Mapping):
        sch_pins = netlist
    if sch_pins:
        for ref, ref_pins in sch_pins.items():
            if isinstance(ref_pins, Mapping):
                pins[str(ref)] = {str(k): str(v) for k, v in ref_pins.items()}
        sources.append("netlist")
    for ref, ref_pins in pins.items():
        pins[ref] = {k: v for k, v in ref_pins.items() if v}
    return _Circuit(pins=pins, values=values, source="+".join(sources) or "none")


def _ground_nets(
    intent: Mapping[str, Any], board: BoardGeometry | None, circuit: _Circuit
) -> tuple[set[str], str]:
    powers = _as_mapping(intent.get("powers"))
    down = {n for n, k in powers.items() if k == "down"}
    if down:
        return down, "declared"
    inferred: set[str] = set()
    if board is not None:
        inferred.update(n for n in board.nets if is_ground_net(n, board))
    for ref_pins in circuit.pins.values():
        inferred.update(n for n in ref_pins.values() if is_ground_net(n, board))
    return inferred, "inferred"


def _is_positive_power_net(
    name: str, board: BoardGeometry | None, gnd: set[str]
) -> bool:
    cleaned = (name or "").strip()
    if not cleaned or cleaned.startswith("$") or is_unassigned_net_name(cleaned):
        return False
    if name in gnd or is_ground_net(
        name, board, include_aliases=True, include_pack_negative=True
    ):
        return False
    leaf = cleaned.rsplit("/", 1)[-1].strip() if cleaned.startswith("/") else cleaned
    segs = split_compound_net_segments(cleaned)
    if (
        is_config_or_control_net(cleaned)
        or _POWER_CONTROL_SIGNAL_RE.search(leaf)
        or any(_POWER_CONTROL_SIGNAL_RE.search(seg) for seg in segs)
    ):
        return False
    if _NEGATIVE_RAIL_RE.search(leaf) or any(_NEGATIVE_RAIL_RE.search(seg) for seg in segs):
        return False
    volts = guess_voltage_from_net_name(cleaned)
    if volts is not None and volts <= 0.0:
        return False
    if board is not None:
        info = board.nets.get(name)
        if info is not None and info.is_power:
            return True
    return bool(is_power_or_supply_net(cleaned) or is_polar_power_bus_net(cleaned))


def _positive_power_nets(
    intent: Mapping[str, Any],
    board: BoardGeometry | None,
    circuit: _Circuit,
    gnd: set[str],
) -> tuple[set[str], str]:
    powers = _as_mapping(intent.get("powers"))
    up = {n for n, k in powers.items() if k == "up"}
    if up:
        return up, "declared"
    inferred: set[str] = set()
    if board is not None:
        inferred.update(
            n for n in board.nets if _is_positive_power_net(n, board, gnd)
        )
    for ref_pins in circuit.pins.values():
        inferred.update(
            n for n in ref_pins.values() if _is_positive_power_net(n, board, gnd)
        )
    return inferred, "inferred"


def _intent_polarity(
    rep: GateReport,
    parts: list[dict[str, Any]],
    circuit: _Circuit,
    gnd: set[str],
    pos_power: set[str] | None = None,
) -> int:
    checked = 0
    positive_rails = pos_power or set()
    for part in sorted(parts, key=lambda p: str(p.get("ref") or "")):
        pol = part.get("polarity") or {}
        if not pol:
            continue
        ref = part["ref"]
        if part.get("role") == "shunt":
            checked += 1
            continue
        ref_pins = circuit.pins.get(ref)
        if ref_pins is None:
            rep.skip(f"I001 {ref}", f"{ref}: part not found in the netlist; polarity not judged.")
            continue
        checked += 1
        plus_on_gnd: list[tuple[str, str]] = []
        minus_on_pos: list[tuple[str, str]] = []
        for pin, mark in sorted(pol.items()):
            net = ref_pins.get(pin, "")
            if mark == "+" and net in gnd:
                plus_on_gnd.append((pin, net))
            elif mark == "-" and net in positive_rails:
                minus_on_pos.append((pin, net))
        if plus_on_gnd and minus_on_pos:
            plus_desc = ", ".join(
                f"pin {pin} ('+') on ground net {net}" for pin, net in plus_on_gnd
            )
            minus_desc = ", ".join(
                f"pin {pin} ('-') on positive rail {net}" for pin, net in minus_on_pos
            )
            nets = tuple(
                dict.fromkeys([*(net for _, net in plus_on_gnd), *(net for _, net in minus_on_pos)])
            )
            rep.error(
                "I001",
                f"{ref} is wired backwards: {plus_desc} and {minus_desc} "
                "(polarised part reversed).",
                fix=(
                    f"Rotate or rewire {ref} so '+' sits on the higher-potential net and '-' sits "
                    "on the lower-potential net; mark a clamp/TVS with role 'shunt' if this is "
                    "intentional."
                ),
                refdes=(ref,),
                nets=nets,
            )
        elif plus_on_gnd:
            if len(plus_on_gnd) == 1:
                pin, net = plus_on_gnd[0]
                msg = (
                    f"{ref} pin {pin} is marked '+' but sits on ground net {net} "
                    "(polarised part wired backwards)."
                )
                fix = (
                    f"Rotate or rewire {ref} so pin {pin} sits on the higher-potential net; "
                    "mark a clamp/TVS with role 'shunt' if this is intentional."
                )
            else:
                desc = ", ".join(f"pin {pin} on ground net {net}" for pin, net in plus_on_gnd)
                msg = f"{ref} has '+' pins on ground ({desc}) (polarised part wired backwards)."
                fix = (
                    f"Rotate or rewire {ref} so '+' pins sit on the higher-potential net; "
                    "mark a clamp/TVS with role 'shunt' if this is intentional."
                )
            rep.error(
                "I001",
                msg,
                fix=fix,
                refdes=(ref,),
                nets=tuple(dict.fromkeys(net for _, net in plus_on_gnd)),
            )
        elif minus_on_pos:
            if len(minus_on_pos) == 1:
                pin, net = minus_on_pos[0]
                msg = (
                    f"{ref} pin {pin} is marked '-' but sits on positive power rail {net} "
                    "(polarised part wired backwards)."
                )
                fix = (
                    f"Rotate or rewire {ref} so pin {pin} sits on the lower-potential net; "
                    "mark a clamp/TVS with role 'shunt' if this is intentional."
                )
            else:
                desc = ", ".join(
                    f"pin {pin} on positive rail {net}" for pin, net in minus_on_pos
                )
                msg = (
                    f"{ref} has '-' pins on positive power rail ({desc}) "
                    "(polarised part wired backwards)."
                )
                fix = (
                    f"Rotate or rewire {ref} so '-' pins sit on the lower-potential net; "
                    "mark a clamp/TVS with role 'shunt' if this is intentional."
                )
            rep.error(
                "I001",
                msg,
                fix=fix,
                refdes=(ref,),
                nets=tuple(dict.fromkeys(net for _, net in minus_on_pos)),
            )
    return checked


def _intent_decoupling(
    rep: GateReport,
    intent: Mapping[str, Any],
    circuit: _Circuit,
    gnd: set[str],
) -> int:
    dec = intent.get("decoupling")
    if not isinstance(dec, Mapping):
        return 0
    targets = list(dec.get("nets") or [])
    if dec.get("all_up"):
        ups = [n for n, k in _as_mapping(intent.get("powers")).items() if k == "up"]
        targets.extend({"net": n, "min_caps": 1, "gnd": ""} for n in sorted(ups))
    if not targets:
        rep.skip("I002", "decoupling requested but no supply nets are declared (powers 'up').")
        return 0
    checked = 0
    for tgt in targets:
        net, min_caps, want_gnd = tgt["net"], int(tgt.get("min_caps") or 1), tgt.get("gnd", "")
        grounds = {want_gnd} if want_gnd else gnd
        if not grounds:
            rep.skip(f"I002 {net}", f"{net}: no ground net is known; decoupling not judged.")
            continue
        checked += 1
        caps = sorted(
            ref
            for ref, ref_pins in circuit.pins.items()
            if _CAP_REF_RE.match(ref)
            and net in ref_pins.values()
            and any(n in grounds for n in ref_pins.values())
        )
        if len(caps) < min_caps:
            rep.error(
                "I002",
                f"supply net {net} has {len(caps)} decoupling capacitor(s) to ground "
                f"(declared minimum {min_caps}).",
                fix=f"Add a 100nF capacitor between {net} and ground near each load.",
                nets=(net,),
                refdes=tuple(caps),
                metrics={"caps": len(caps), "min_caps": min_caps},
            )
    return checked


def _intent_pairs(
    rep: GateReport, intent: Mapping[str, Any], circuit: _Circuit
) -> int:
    checked = 0
    placed_only = str(intent.get("mode") or "") == "placed-only"
    for pair in intent.get("pairs") or []:
        if len(pair) != 2 or not all(pair):
            continue
        a, b = pair
        checked += 1
        ca, cb = circuit.net_pin_count(a), circuit.net_pin_count(b)
        if ca == 0 or cb == 0 or ca != cb:
            rep.error(
                "I003",
                f"declared pair {a}/{b} is missing or unbalanced ({a}: {ca} pin(s), "
                f"{b}: {cb} pin(s)).",
                fix="Connect both legs of the pair to the same number of pins.",
                nets=(a, b),
                metrics={"pins_a": ca, "pins_b": cb},
            )
        elif not placed_only:
            rep.warning(
                "I006",
                f"declared pair {a}/{b} is balanced in the netlist, but gap, skew and length "
                "are not verified as a pair here.",
                fix=(
                    "Declare pcb.review pairMaxSkewMil for skew, and run 'eprjphys signal "
                    "impedance' for differential impedance and coupling."
                ),
                nets=(a, b),
            )
    return checked


def _intent_values(
    rep: GateReport, intent: Mapping[str, Any], circuit: _Circuit
) -> int:
    checked = 0
    for vr in intent.get("value_range") or []:
        ref = vr.get("ref", "")
        lo, hi = parse_engineering_value(vr.get("min")), parse_engineering_value(vr.get("max"))
        if lo is None and hi is None:
            rep.skip(f"I004 {ref}", f"{ref}: valueRange has no parseable min or max; not judged.")
            continue
        if ref not in circuit.values and ref not in circuit.pins:
            rep.error(
                "I004",
                f"valueRange: unknown reference {ref or '(missing ref)'}.",
                fix="Check the ref against the design parts.",
                refdes=(ref,) if ref else (),
            )
            continue
        raw = circuit.values.get(ref, "")
        val = parse_engineering_value(raw)
        if val is None:
            rep.warning(
                "I004",
                f"{ref} value '{raw}' cannot be parsed; range not judged.",
                fix=f"Give {ref} an engineering value such as '4k7' or '100nF'.",
                refdes=(ref,),
            )
            continue
        checked += 1
        if (lo is not None and val < lo) or (hi is not None and val > hi):
            rep.error(
                "I004",
                f"{ref} value {raw} ({val:g}) is outside the declared range "
                f"[{'' if lo is None else f'{lo:g}'}, {'' if hi is None else f'{hi:g}'}].",
                fix=f"Change {ref} to a value inside the declared range.",
                refdes=(ref,),
                metrics={"value": val, "min": lo, "max": hi},
            )
    return checked


def _rail_voltage(name: str) -> float | None:
    m = _RAIL_VOLT_RE.match(name)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = _LEAD_VOLT_RE.match(name)
    return float(m.group(1)) if m else None


def _intent_dividers(
    rep: GateReport, intent: Mapping[str, Any], circuit: _Circuit, gnd: set[str]
) -> int:
    checked = 0
    for dv in intent.get("dividers") or []:
        top, bot, inp, outp = dv["top"], dv["bottom"], dv["input"], dv["output"]
        label = f"{top}/{bot}"
        if not top or not bot:
            rep.skip(f"I005 {label}", "divider needs top and bottom resistors; not judged.")
            continue
        missing = [r for r in (top, bot) if r not in circuit.pins]
        if missing:
            rep.error(
                "I005",
                f"divider {label}: unknown part(s) {', '.join(missing)}.",
                fix="Check the divider refs against the design parts.",
                refdes=tuple(missing),
            )
            continue
        checked += 1
        top_nets = set(circuit.pins[top].values())
        bot_nets = set(circuit.pins[bot].values())
        if not outp:
            shared = sorted((top_nets & bot_nets) - gnd)
            outp = shared[0] if len(shared) == 1 else ""
        problems = []
        if not outp:
            problems.append(f"{top} and {bot} share no single non-ground output net")
        elif outp not in top_nets or (inp and inp not in top_nets):
            problems.append(f"{top} must connect {inp or '(input)'} and {outp}")
        if outp and (outp not in bot_nets or not (bot_nets & gnd)):
            problems.append(f"{bot} must connect {outp} and ground")
        if problems:
            rep.error(
                "I005",
                f"divider {label} is wired wrong: {'; '.join(problems)}.",
                fix="Wire top between input and output, bottom between output and ground.",
                refdes=(top, bot),
                nets=tuple(n for n in (inp, outp) if n),
            )
            continue
        rt = parse_engineering_value(circuit.values.get(top))
        rb = parse_engineering_value(circuit.values.get(bot))
        if rt is None or rb is None or rt <= 0 or rb <= 0:
            rep.warning(
                "I005",
                f"divider {label}: resistor values cannot be parsed "
                f"({top}={circuit.values.get(top)!r}, {bot}={circuit.values.get(bot)!r}); "
                "ratio not judged.",
                fix="Give both divider resistors engineering values.",
                refdes=(top, bot),
            )
            continue
        ratio = rb / (rt + rb)
        if dv.get("ratio") is not None:
            tol = dv["tol"] if dv.get("tol") is not None else _DIVIDER_DEFAULT_TOL
            if abs(ratio - dv["ratio"]) > tol + _EPS:
                rep.error(
                    "I005",
                    f"divider {label}: ratio {ratio:.4f} differs from declared "
                    f"{dv['ratio']:.4f} by more than {tol:g}.",
                    fix=f"Pick {top}/{bot} so that bottom/(top+bottom) = {dv['ratio']:.4f}.",
                    refdes=(top, bot),
                    metrics={
                        "ratio": ratio,
                        "declared_ratio": dv["ratio"],
                        "tol": tol,
                        "tolerance_source": "declared" if dv.get("tol") is not None else "default",
                    },
                )
        if dv.get("vref") is None:
            continue
        vout = dv["vref"] * (rt + rb) / rb
        expected = dv.get("vout")
        if expected is None and inp:
            expected = _rail_voltage(inp)
        if expected is None or expected <= 0:
            rep.skip(
                f"I005 {label} vout",
                f"divider {label}: vref given but no vout and no voltage in the input name.",
            )
            continue
        vtol = dv["vtol"] if dv.get("vtol") is not None else _DIVIDER_DEFAULT_VTOL
        if abs(vout - expected) > vtol * expected + _EPS:
            rep.error(
                "I005",
                f"divider {label}: vref {dv['vref']:g} V sets {vout:.4f} V, expected "
                f"{expected:g} V (+/-{vtol * 100:g}%).",
                fix=f"Recalculate {top}/{bot} so vref*(top+bottom)/bottom = {expected:g} V.",
                refdes=(top, bot),
                nets=tuple(n for n in (inp, outp) if n),
                metrics={
                    "vout_v": vout,
                    "expected_v": expected,
                    "vtol": vtol,
                    "tolerance_source": "declared" if dv.get("vtol") is not None else "default",
                },
            )
    return checked


def _intent_pinout_source(rep: GateReport, parts: list[dict[str, Any]]) -> int:
    checked = 0
    for part in parts:
        names = part.get("symbol_pins")
        if not isinstance(names, list) or len(names) < _I007_MIN_PINS:
            continue
        checked += 1
        if part.get("ic") or part.get("pinout_source"):
            continue
        value = str(part.get("value") or "").strip()
        gpio = any(_GPIO_PIN_RE.search(n) for n in names)
        if gpio or _MPN_VALUE_RE.match(value):
            rep.error(
                "I007",
                f"{part['ref']}: a real-chip pinout ({len(names)} pins) is hand-authored "
                "without a pinoutSource.",
                fix=(
                    "Use a library symbol (ic), or cite the datasheet in pinoutSource "
                    "(document, revision, page/table)."
                ),
                refdes=(part["ref"],),
                metrics={"pins": len(names)},
            )
    return checked


def _intent_roles(rep: GateReport, parts: list[dict[str, Any]], circuit: _Circuit) -> int:
    checked = 0
    for part in sorted(parts, key=lambda p: str(p.get("ref") or "")):
        roles: dict[str, str] = part.get("roles") or {}
        pin_roles: dict[str, list[str]] = part.get("pin_roles") or {}
        required = part.get("required_roles") or []
        if not pin_roles or (not roles and not required):
            continue
        ref = part["ref"]
        checked += 1
        for role in sorted(required):
            if role not in roles:
                rep.error(
                    "I008",
                    f"{ref}: required role {role} is not bound to a net.",
                    fix=f"Bind {ref} role {role} to a net in parts[].roles.",
                    refdes=(ref,),
                )
        claimed: dict[str, tuple[str, str]] = {}
        for role in sorted(roles):
            net = roles[role]
            if role not in pin_roles:
                continue
            for pin in sorted(pin_roles[role]):
                prev = claimed.get(pin)
                if prev is not None and prev[1] != net:
                    rep.error(
                        "I008",
                        f"{ref} pin {pin}: role {role} binds {net} but role {prev[0]} binds "
                        f"{prev[1]}.",
                        fix=f"Bind {ref} roles that share pin {pin} to the same net.",
                        refdes=(ref,),
                        nets=(prev[1], net),
                    )
                    continue
                claimed[pin] = (role, net)
        actual_pins = circuit.pins.get(ref)
        if actual_pins is None:
            rep.error(
                "I008",
                f"{ref}: part not found in the netlist; role bindings cannot be verified.",
                fix=(
                    f"Ensure {ref} exists in the schematic/PCB netlist, "
                    "or fix the refdes in parts[]."
                ),
                refdes=(ref,),
            )
            continue
        for pin in sorted(claimed):
            role, net = claimed[pin]
            actual = actual_pins.get(pin, "")
            if not actual or is_unassigned_net_name(actual):
                rep.error(
                    "I008",
                    f"{ref} pin {pin}: role {role} binds {net} but the pin is unconnected.",
                    fix=f"Connect {ref} pin {pin} to {net}, or fix the role binding.",
                    refdes=(ref,),
                    nets=(net,),
                )
            elif actual != net:
                rep.error(
                    "I008",
                    f"{ref} pin {pin}: role {role} binds {net} but the circuit has {actual}.",
                    fix=f"Connect {ref} pin {pin} to {net}, or fix the role binding.",
                    refdes=(ref,),
                    nets=(net, actual),
                )
    return checked


def _run_intent(
    rep: GateReport,
    board: BoardGeometry | None,
    intent: Mapping[str, Any],
    netlist: Any,
) -> tuple[int, str, str]:
    parts = list(intent.get("parts") or [])
    circuit = _build_circuit(board, netlist, parts)
    gnd, gnd_source = _ground_nets(intent, board, circuit)
    pos_power, _pos_power_source = _positive_power_nets(intent, board, circuit, gnd)
    checked = _intent_polarity(rep, parts, circuit, gnd, pos_power)
    checked += _intent_decoupling(rep, intent, circuit, gnd)
    checked += _intent_pairs(rep, intent, circuit)
    checked += _intent_values(rep, intent, circuit)
    checked += _intent_dividers(rep, intent, circuit, gnd)
    checked += _intent_pinout_source(rep, parts)
    checked += _intent_roles(rep, parts, circuit)
    return checked, circuit.source, gnd_source


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _bare_unit_mm(review: Mapping[str, Any]) -> float:
    """A raw official ``pcb.review`` (any ``*Mil`` key) puts bare ``fixed`` poses in mil."""

    def has_mil(obj: Any) -> bool:
        if isinstance(obj, Mapping):
            return any(str(k).endswith("Mil") or has_mil(v) for k, v in obj.items())
        if isinstance(obj, (list, tuple)):
            return any(has_mil(v) for v in obj)
        return False

    return MIL_TO_MM if has_mil(review) else 1.0


def run_assertions(
    board: BoardGeometry | None,
    *,
    review: Mapping[str, Any] | None,
    intent: Mapping[str, Any] | None,
    netlist: SchematicLayoutSnapshot | Mapping[str, Mapping[str, str]] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Run ``pcb.review`` (R001-R104) and intent (I001-I008); return a gate report dict.

    ``review`` and ``intent`` may be raw blocks (camelCase ``Mil`` fields, or snake_case ``_mm``
    fields) or the output of :func:`normalize_design_json`. A bare unit-less ``fixed`` pose in a
    raw ``review`` is read as mm. ``netlist`` is a ``{refdes: {pin: net}}`` map or a schematic
    snapshot. It overrides the board pads per part.
    """
    review_n = (
        _normalize_review(review, bare_unit_mm=_bare_unit_mm(review)) if review else None
    )
    intent_n = _normalize_intent(intent) if intent else None
    if review_n is not None and intent_n and intent_n.get("pairs"):
        review_n["pairs"] = review_n["pairs"] + [
            p for p in intent_n["pairs"] if p not in review_n["pairs"]
        ]
    if review_n is None and not intent_n:
        return not_runnable_report(
            GATE_NAME,
            "no pcb.review / placement_review or expect / design_intent declaration was given.",
            scope=SCOPE_NOTE,
        )

    rep = GateReport(GATE_NAME, scope=SCOPE_NOTE, strict=strict)
    checked_review = checked_intent = 0
    netlist_source = ground_source = ""
    if review_n is not None:
        checked_review = _run_review(rep, board, review_n)
    else:
        rep.skip("review", "no pcb.review declaration; placement and routing not reviewed.")
        if intent_n and intent_n.get("pairs"):
            for a, b in (p for p in intent_n["pairs"] if len(p) == 2):
                rep.skip(
                    f"R104 pair {a}/{b}",
                    f"pair {a}/{b}: no explicit pairMaxSkewMil; pair skew is NOT_VERIFIED.",
                )
    if intent_n:
        checked_intent, netlist_source, ground_source = _run_intent(
            rep, board, intent_n, netlist
        )
    rep.summary(
        checked=checked_review + checked_intent,
        checked_review=checked_review,
        checked_intent=checked_intent,
        netlist_source=netlist_source or None,
        ground_source=ground_source or None,
    )
    return rep.build()


# ---------------------------------------------------------------------------
# Compatibility wrapper for the earlier object-style API
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssertionFindingView:
    """Read-only view of one finding (``refdes``/``net`` joined with commas)."""

    code: str
    severity: str
    message: str
    fix: str = ""
    refdes: str | None = None
    net: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass(slots=True)
class DeclarativeAssertionsResult:
    """Wraps the gate report dict; ``to_dict()`` returns the report itself."""

    report: dict[str, Any]

    @property
    def findings(self) -> list[AssertionFindingView]:
        return [
            AssertionFindingView(
                code=f["code"],
                severity=f["severity"],
                message=f["message"],
                fix=f.get("fix", ""),
                refdes=",".join(f["refdes"]) if f.get("refdes") else None,
                net=",".join(f["nets"]) if f.get("nets") else None,
                metrics=dict(f.get("metrics") or {}),
            )
            for f in self.report.get("findings", [])
        ]

    @property
    def skipped(self) -> list[dict[str, str]]:
        return list(self.report.get("skipped", []))

    @property
    def scope(self) -> str:
        return str(self.report.get("scope", SCOPE_NOTE))

    @property
    def summary(self) -> dict[str, Any]:
        return dict(self.report.get("summary", {}))

    @property
    def error_count(self) -> int:
        return int(self.summary.get("errors", 0))

    @property
    def warning_count(self) -> int:
        return int(self.summary.get("warnings", 0))

    @property
    def checked_count(self) -> int:
        return int(self.summary.get("checked", 0))

    @property
    def passed(self) -> bool:
        return bool(self.report.get("ok", False)) and bool(
            self.report.get("runnable", False)
        )

    def to_dict(self) -> dict[str, Any]:
        out = dict(self.report)
        out["passed"] = self.passed
        return out


def run_declarative_assertions(
    board: BoardGeometry | None = None,
    *,
    design: Mapping[str, Any] | None = None,
    placement_review: Mapping[str, Any] | None = None,
    design_intent: Mapping[str, Any] | None = None,
    schematic: SchematicLayoutSnapshot | None = None,
    strict: bool = False,
) -> DeclarativeAssertionsResult:
    """Merge ``design.json`` and yaml blocks, then run :func:`run_assertions`."""
    review, intent, _rules = normalize_design_json(design)
    extra_review, extra_intent, _ = normalize_design_json(
        {
            **({"placement_review": placement_review} if placement_review else {}),
            **({"design_intent": design_intent} if design_intent else {}),
        }
    )
    if extra_review is not None:
        review = extra_review if review is None else _merge_normalized(review, extra_review)
    if extra_intent is not None:
        intent = extra_intent if intent is None else _merge_normalized(intent, extra_intent)
    report = run_assertions(board, review=review, intent=intent, netlist=schematic, strict=strict)
    return DeclarativeAssertionsResult(report)


def evaluate_placement_review(
    board: BoardGeometry, review_spec: Mapping[str, Any]
) -> DeclarativeAssertionsResult:
    """Deprecated shim: review only (``review_spec`` is a raw or normalised review block)."""
    return DeclarativeAssertionsResult(run_assertions(board, review=review_spec, intent=None))


def evaluate_design_intent(
    board: BoardGeometry | None,
    spec: Mapping[str, Any],
    *,
    schematic: SchematicLayoutSnapshot | None = None,
) -> DeclarativeAssertionsResult:
    """Deprecated shim: intent only (``spec`` is a design.json or a design_intent block)."""
    _, intent, _ = normalize_design_json(spec)
    if intent is None:
        intent = _normalize_intent(spec)
    return DeclarativeAssertionsResult(
        run_assertions(board, review=None, intent=intent, netlist=schematic)
    )


__all__ = [
    "GATE_NAME",
    "SCOPE_NOTE",
    "AssertionFindingView",
    "DeclarativeAssertionsResult",
    "evaluate_design_intent",
    "evaluate_placement_review",
    "normalize_design_json",
    "run_assertions",
    "run_declarative_assertions",
]
