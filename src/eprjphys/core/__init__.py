"""Neutral board geometry IR, physical units, and power-intent schema.

Top-level package exports are resolved lazily (PEP 562) so importing lightweight
stdlib-only submodules such as ``eprjphys.core.stdio_args`` or
``eprjphys.core.primitives`` does not eagerly import ``numpy`` or ``yaml`` on
CLI cold start.
"""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "DevicePowerIntent": ("eprjphys.core.intent", "DevicePowerIntent"),
    "PowerIntent": ("eprjphys.core.intent", "PowerIntent"),
    "PowerRailIntent": ("eprjphys.core.intent", "PowerRailIntent"),
    "draft_power_intent_from_board": ("eprjphys.core.intent", "draft_power_intent_from_board"),
    "draft_power_intent_from_netlist": ("eprjphys.core.intent", "draft_power_intent_from_netlist"),
    "dump_power_intent": ("eprjphys.core.intent", "dump_power_intent"),
    "is_ground_net_name": ("eprjphys.core.intent", "is_ground_net_name"),
    "is_power_net_name": ("eprjphys.core.intent", "is_power_net_name"),
    "load_power_intent": ("eprjphys.core.intent", "load_power_intent"),
    "BoardGeometry": ("eprjphys.core.ir", "BoardGeometry"),
    "BoardOutline": ("eprjphys.core.ir", "BoardOutline"),
    "Component": ("eprjphys.core.ir", "Component"),
    "CopperPolygon": ("eprjphys.core.ir", "CopperPolygon"),
    "KeepoutRegion": ("eprjphys.core.ir", "KeepoutRegion"),
    "NetInfo": ("eprjphys.core.ir", "NetInfo"),
    "Pad": ("eprjphys.core.ir", "Pad"),
    "PourRegion": ("eprjphys.core.ir", "PourRegion"),
    "StackupLayer": ("eprjphys.core.ir", "StackupLayer"),
    "TraceSegment": ("eprjphys.core.ir", "TraceSegment"),
    "Via": ("eprjphys.core.ir", "Via"),
    "PREC_A": ("eprjphys.core.payload", "PREC_A"),
    "PREC_DRC_MM": ("eprjphys.core.payload", "PREC_DRC_MM"),
    "PREC_GRID": ("eprjphys.core.payload", "PREC_GRID"),
    "PREC_J": ("eprjphys.core.payload", "PREC_J"),
    "PREC_MIL": ("eprjphys.core.payload", "PREC_MIL"),
    "PREC_MM": ("eprjphys.core.payload", "PREC_MM"),
    "PREC_MOHM": ("eprjphys.core.payload", "PREC_MOHM"),
    "PREC_MV": ("eprjphys.core.payload", "PREC_MV"),
    "PREC_PCT": ("eprjphys.core.payload", "PREC_PCT"),
    "PREC_RATIO": ("eprjphys.core.payload", "PREC_RATIO"),
    "PREC_TEMP_C": ("eprjphys.core.payload", "PREC_TEMP_C"),
    "PREC_V": ("eprjphys.core.payload", "PREC_V"),
    "PREC_W": ("eprjphys.core.payload", "PREC_W"),
    "VOLATILE_KEYS": ("eprjphys.core.payload", "VOLATILE_KEYS"),
    "canonical_digest": ("eprjphys.core.payload", "canonical_digest"),
    "compact_value": ("eprjphys.core.payload", "compact_value"),
    "crossing_sort_key": ("eprjphys.core.payload", "crossing_sort_key"),
    "drc_issue_sort_key": ("eprjphys.core.payload", "drc_issue_sort_key"),
    "dumps_canonical": ("eprjphys.core.payload", "dumps_canonical"),
    "dumps_canonical_yaml": ("eprjphys.core.payload", "dumps_canonical_yaml"),
    "error_envelope": ("eprjphys.core.payload", "error_envelope"),
    "hotspot_sort_key": ("eprjphys.core.payload", "hotspot_sort_key"),
    "normalize_path_str": ("eprjphys.core.payload", "normalize_path_str"),
    "quantize_float": ("eprjphys.core.payload", "quantize_float"),
    "quantize_grid": ("eprjphys.core.payload", "quantize_grid"),
    "sanitize_error_text": ("eprjphys.core.payload", "sanitize_error_text"),
    "thermal_hotspot_sort_key": ("eprjphys.core.payload", "thermal_hotspot_sort_key"),
    "truncate_top_n": ("eprjphys.core.payload", "truncate_top_n"),
    "via_sort_key": ("eprjphys.core.payload", "via_sort_key"),
    "CU_ALPHA_20C": ("eprjphys.core.units", "CU_ALPHA_20C"),
    "CU_RHO_20C": ("eprjphys.core.units", "CU_RHO_20C"),
    "MIL_TO_METERS": ("eprjphys.core.units", "MIL_TO_METERS"),
    "MM_TO_METERS": ("eprjphys.core.units", "MM_TO_METERS"),
    "OZ_TO_METERS": ("eprjphys.core.units", "OZ_TO_METERS"),
    "epcb2_poured_units_to_mm": ("eprjphys.core.units", "epcb2_poured_units_to_mm"),
    "epcb2_units_to_mm": ("eprjphys.core.units", "epcb2_units_to_mm"),
    "mil_to_m": ("eprjphys.core.units", "mil_to_m"),
    "mil_to_mm": ("eprjphys.core.units", "mil_to_mm"),
    "mm_to_m": ("eprjphys.core.units", "mm_to_m"),
    "oz_to_m": ("eprjphys.core.units", "oz_to_m"),
}

__all__ = sorted(_LAZY_ATTRS)


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        module_name, attr_name = target
        mod = importlib.import_module(module_name)
        value = getattr(mod, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))
