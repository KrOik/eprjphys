"""Shared discovery contract for geometry previews and joint field studies."""

from __future__ import annotations


def _object(props, *required):
    schema = {"type": "object", "additionalProperties": False, "properties": props}
    if required:
        schema["required"] = list(required)
    return schema


def _list(items, **options):
    return {"type": "array", "items": items, **options}


_NUM = {"type": "number"}
_POS = {"type": "number", "exclusiveMinimum": 0}
_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_XY = {"x_mm": _NUM, "y_mm": _NUM}
_PAIR = _list(_NUM, minItems=2, maxItems=2)
_MASK = _list(_PAIR, minItems=1, description="Ascending positive [Hz, ohm] limits.")
_VIA = _object(
    {**_XY, "net": _STR, "drill_mm": _POS, "pad_mm": _POS, "start_layer": _STR, "end_layer": _STR},
    "x_mm",
    "y_mm",
)
_WIDTH = _object(
    {"trace_index": {"type": "integer", "minimum": 0}, "target_width_mm": _POS},
    "trace_index",
    "target_width_mm",
)
_STRAP = _object(
    {**_XY, "net": _STR, "layer": _STR, "target_width_mm": _POS},
    "layer",
    "x_mm",
    "y_mm",
    "target_width_mm",
)
_MLCC = _object({"refdes": _STR, "mpn": _STR}, "refdes", "mpn")
GEOMETRY_REQUESTS = _list(
    {
        "type": "object",
        "oneOf": [
            {
                **_object(
                    {
                        "kind": {"type": "string", "enum": ["widen_trace", "shove_trace"]},
                        "patch_id": _STR,
                        "net": _STR,
                        "layer": _STR,
                        **_WIDTH["properties"],
                        "start_mm": _PAIR,
                        "end_mm": _PAIR,
                        **_XY,
                    },
                    "target_width_mm",
                ),
                "anyOf": [
                    {"required": ["trace_index"]},
                    {"required": ["kind", "layer", "start_mm", "end_mm"]},
                    {"required": ["kind", "layer", "x_mm", "y_mm"]},
                ],
            },
            *[
                _object(
                    {
                        "kind": {"type": "string", "enum": kinds},
                        "net": _STR,
                        "patch_id": _STR,
                        **schema["properties"],
                    },
                    "kind",
                    *schema["required"],
                )
                for kinds, schema in (
                    (["add_copper_strap"], _STRAP),
                    (["add_current_via", "add_stitching_via", "add_thermal_via"], _VIA),
                    (["fit_mlcc"], _MLCC),
                )
            ],
            {
                "type": "object",
                "description": "Proposal with exact routes_mm or original BOM binding.",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "widen_trace",
                            "shove_trace",
                            "add_copper_strap",
                            "fit_mlcc",
                            "add_current_via",
                            "add_stitching_via",
                            "add_thermal_via",
                        ],
                    },
                    "layer": _STR,
                    "net": _STR,
                    "params": {"type": "object"},
                },
                "required": ["kind", "layer", "net", "params"],
            },
        ],
    },
    maxItems=128,
    description=(
        "On the selected rail, give a board-local trace index, a neck location or a through "
        "via site in mm, or fit_mlcc with refdes and mpn. The solver checks the proposed edit."
    ),
)
_AC = _object(
    {
        "frequency_hz": _POS,
        "frequencies_hz": _list(_POS),
        "f_min_hz": _POS,
        "f_max_hz": _POS,
        "n_points": {"type": "integer"},
        "max_ac_cells": {"type": "integer"},
        "reference_point": {"type": "object"},
        "sweep_solver": _STR,
        "aggressors": _list({"type": "object"}),
        "victims": _list({"type": "object"}),
        "include_skin_effect": _BOOL,
        "include_inductance": _BOOL,
        "include_plane_capacitance": _BOOL,
        "include_trace_mutual": _BOOL,
        "include_decaps": {"type": "boolean", "enum": [True]},
    }
)
CATALOG = {
    "type": "object",
    "maxProperties": 128,
    "description": "Key by MPN. Class-II dielectrics need bias_curve or kappa_rated.",
    "additionalProperties": {
        "type": "object",
        "required": [
            "package",
            "manufacturer",
            "nominal_f",
            "rated_v",
            "esr_ohm",
            "esl_h",
            "dielectric",
        ],
        "properties": {
            "package": _STR,
            "manufacturer": _STR,
            "nominal_f": _POS,
            "rated_v": _POS,
            "esr_ohm": _POS,
            "esl_h": _POS,
            "dielectric": _STR,
            "kappa_rated": _NUM,
            "bias_curve": _list(_PAIR),
            "temperature_curve": _list(_PAIR),
        },
    },
}
PDN = _object(
    {
        "band_hz": _PAIR,
        "points": {"type": "integer", "minimum": 3, "maximum": 8193},
        "source_r_ohm": _POS,
        "source_l_nh": {"type": "number", "minimum": 0},
    }
)
JOINT_SYNTHESIS = {
    **_object(
        {
            "budget": {
                **_object({k: {"type": "integer", "minimum": 0, "maximum": 32} for k in "KWM"}),
                "description": "K vias, W width/strap edits, M same-package MLCCs. Total <= 48.",
            },
            "candidates": {
                **_object(
                    {
                        k: _list(v, maxItems=128)
                        for k, v in (
                            ("vias", _VIA),
                            ("widths", _WIDTH),
                            ("straps", _STRAP),
                            ("mlcc", _MLCC),
                        )
                    }
                ),
                "description": "Omit a family for auto search. Use [] to disable. Explicit "
                "widths or straps suppress automatic generation of the other.",
            },
            "targets": _object(
                {"drop_mv": _POS, "loop_mask": _MASK, "transfer_mask": _MASK, "pdn_mask": _MASK}
            ),
            "weights": _object(
                {
                    k: {"type": "number", "minimum": 0, "maximum": 1e6}
                    for k in ("dc", "pdn", "antiresonance", "loop", "transfer")
                }
            ),
            "ac": _AC,
            "catalog": CATALOG,
            "pdn": PDN,
            "dx_mm": _POS,
            "temp_c": _NUM,
            "gnd_net": _STR,
            "sink_currents": {"type": "object"},
            "sink_weights": {"type": "object"},
            "include_return_dc": _BOOL,
            "include_curves": _BOOL,
            "include_singleton_summary": {"type": "boolean", "default": True},
            "singleton_top_n": {"type": "integer", "minimum": 0, "maximum": 64, "default": 16},
            "via_source": {"type": "string", "enum": ["field", "stitch", "hybrid"]},
            "auto_limit": {"type": "integer", "minimum": 1, "maximum": 64},
            "max_exact_sets": {"type": "integer", "minimum": 0, "maximum": 10000},
            "swap_passes": {"type": "integer", "minimum": 0, "maximum": 20},
        },
        "budget",
    ),
    "description": "Rank virtual edits. Inspect review_required, verification and targets_met.",
}
