"""Neutral board geometry IR, physical units, and power-intent schema."""

from __future__ import annotations

from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_netlist,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import (
    CU_ALPHA_20C,
    CU_RHO_20C,
    MIL_TO_METERS,
    MM_TO_METERS,
    OZ_TO_METERS,
    epcb2_units_to_mm,
    mil_to_mm,
    mm_to_m,
    oz_to_m,
)

__all__ = [
    "BoardGeometry",
    "CU_ALPHA_20C",
    "CU_RHO_20C",
    "CopperPolygon",
    "DevicePowerIntent",
    "KeepoutRegion",
    "MIL_TO_METERS",
    "MM_TO_METERS",
    "NetInfo",
    "OZ_TO_METERS",
    "Pad",
    "PowerIntent",
    "PowerRailIntent",
    "StackupLayer",
    "TraceSegment",
    "Via",
    "draft_power_intent_from_netlist",
    "dump_power_intent",
    "epcb2_units_to_mm",
    "load_power_intent",
    "mil_to_mm",
    "mm_to_m",
    "oz_to_m",
]
