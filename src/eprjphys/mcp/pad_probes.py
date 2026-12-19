"""Shared file-backed probes. CLI and MCP use the same argument names and results."""

from __future__ import annotations

from pathlib import Path

from eprjphys.core.query_index import finish_page, search_text, table_page
from eprjphys.naming import PAD_PROBES, PCB_PROFILE
from eprjphys.solvers.board_index import FEATURE_KINDS, VIEWS
from eprjphys.solvers.pad_probes import DEFAULT_GRID_CELLS, MAX_GRID_CELLS, MAX_PAIRS, MAX_PARTS

from .project_cache import Project, read_project
from .query_pages import COLUMNS, PAGE_REF
from .registry import ToolDefinition

ACTIONS = {cmd.mcp: cmd.action for cmd in PAD_PROBES}
PROFILE = PCB_PROFILE
PROFILE_TOOLS = frozenset((*ACTIONS, "eprjphys_board_pinout", "eprjphys_xref_slice"))
PROFILE_EXCLUDED_FIELDS = frozenset(("out_path", "target_document_uuid", "target_client_id"))
PROFILE_GUIDE = (
    "Read saved PCBs. Start with eprjphys_board_neighborhood by board_path, then reuse "
    "board_ref. Select via view=boards, board_path and pcb_index. Verify physical terminals "
    "with view=pads before measuring. Resume with page_ref and offset=page.next_offset. "
    "Trial moves freeze copper. Compare both saved revisions in ONE call using board_ref and "
    "after_board_ref. Omit response_detail to get before, after and deltas. "
    "Use eprjphys_power_resistance only "
    "for fixed ports on saved copper. No writes, placement decisions or DRC."
)
_TEXT = {"type": "string", "minLength": 1}
PCB_INDEX = {"type": "integer", "minimum": 1, "description": "1-based PCB in view=boards."}
_CURRENT = {"type": "number", "minimum": 1e-9, "maximum": 1e6}
_POSE = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_PAIR = {
    "type": "array",
    "description": "Fixed REF.PIN endpoints. Repeated/ambiguous pad names are rejected.",
    "maxItems": MAX_PAIRS,
    "items": {
        "type": "object",
        "properties": {"from_pad": _TEXT, "to_pad": _TEXT},
        "required": ["from_pad", "to_pad"],
        "additionalProperties": False,
    },
}
_NAMES = {"type": "array", "items": _TEXT, "maxItems": MAX_PARTS}
_INDEX = {
    "view": {"type": "string", "enum": ["boards", *VIEWS]},
    "columns": COLUMNS,
    "pad_names": {
        **_NAMES,
        "description": "Exact REF.PIN rows in view=pads, plus all pads of any refs.",
    },
    "nets": _NAMES,
    "kinds": {
        "type": "array",
        "description": "For features. Filter by layer, read layers. Extra columns include "
        "xy_mm, start_mm, end_mm, width_mm, "
        "drill_mm, pad_mm, prohibit_types.",
        "items": {"type": "string", "enum": list(FEATURE_KINDS)},
        "minItems": 1,
        "maxItems": len(FEATURE_KINDS),
        "uniqueItems": True,
    },
    "layer": _TEXT,
    "search": _TEXT,
    "bbox_mm": {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 4,
        "maxItems": 4,
        "description": "[xmin,ymin,xmax,ymax), anchors for parts, centers for pads, "
        "clip envelopes for space. Required closed window for features.",
    },
    "tile_mm": {"type": "number", "minimum": 0.01, "maximum": 1e5},
    "include_feature_counts": {
        "type": "boolean",
        "description": "With view=space and bbox_mm also return feature_counts for the window.",
    },
    "offset": {"type": "integer", "minimum": 0},
    "page_size": {"type": "integer", "minimum": 1, "maximum": 200},
}
_AFTER = {
    "after_board_path": {
        **_TEXT,
        "description": "Compare the same probes on a saved revision. Omit view.",
    },
    "after_pcb_index": PCB_INDEX,
}
_FIELDS = {
    "neighborhood": {
        **_AFTER,
        **_INDEX,
        "refs": {**_NAMES, "description": "Inspect part neighborhoods by exact reference."},
        "moves": {
            "type": "array",
            "maxItems": MAX_PARTS,
            "description": "Per ref: rotate CCW at own or about ref's saved anchor, then shift "
            "in mm. OR set pose_mm or pose_mil=[X,Y,CCW degrees] absolute, +Y up. "
            "With an after board, verify expected poses against saved positions.",
            "items": {
                "type": "object",
                "properties": {
                    "refdes": _TEXT,
                    "about": _TEXT,
                    "pose_mm": _POSE,
                    "pose_mil": _POSE,
                    "dx_mm": {"type": "number", "minimum": -1e5, "maximum": 1e5},
                    "dy_mm": {"type": "number", "minimum": -1e5, "maximum": 1e5},
                    "rotate_deg": {"type": "number", "minimum": -360, "maximum": 360},
                },
                "required": ["refdes"],
                "additionalProperties": False,
            },
        },
        "pairs": _PAIR,
        "radius_mm": {"type": "number", "minimum": 0, "maximum": 1000},
        "clearance_mm": {
            "type": "number",
            "minimum": 0,
            "maximum": 100,
            "description": "Screening threshold only. Defaults to board estimate if available.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 200,
            "description": "Per part and category. In directory views, alias for page_size.",
        },
        "include_routes": {
            "type": "boolean",
            "description": "Trace the saved copper graph for requested pairs.",
        },
    },
    "resistance": {
        **_AFTER,
        "pairs": _PAIR,
        "current_a": {
            **_CURRENT,
            "description": "Independent test current per pair (default 10 mA).",
        },
        "sources": {**_NAMES, "description": "Equipotential source pads for simultaneous loads."},
        "sinks": {
            "type": "array",
            "maxItems": MAX_PARTS,
            "items": {
                "type": "object",
                "properties": {"pad": _TEXT, "current_a": _CURRENT},
                "required": ["pad", "current_a"],
                "additionalProperties": False,
            },
        },
        "dx_mm": {"type": "number", "default": 0.15, "minimum": 0.001, "maximum": 10},
        "grid_origin_mm": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 2,
            "maxItems": 2,
            "description": "Optional shared grid vertex [x,y] in mm. Defaults to [0,0].",
        },
        "check_dx_mm": {
            "type": "number",
            "minimum": 0.001,
            "maximum": 10,
            "description": "Optional finer pitch. Report sensitivity per case at fixed ports.",
        },
        "max_grid_cells": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_GRID_CELLS,
            "default": DEFAULT_GRID_CELLS,
            "description": "Per-grid memory guard. Oversized grids are reported, never coarsened.",
        },
        "temp_c": {"type": "number", "default": 25.0, "minimum": -100, "maximum": 250},
    },
}
_DETAILS = {
    "neighborhood": "Use view=pads for physical PCB nets and REF.PIN. Page catalog, pads, "
    "nets, tiles, outline, hull coverage (space) or intersecting features (kinds) "
    "via page.next_offset. "
    "Omit view for local refs, moves and/or pairs. Frozen copper, no native DRC.",
    "resistance": "Pass either independent pairs or simultaneous sources and sinks on one net. "
    "Check summary.unresolved and each balance. No AC or virtual moves.",
}


def profile_allows(name, arguments):
    return name in PROFILE_TOOLS and not PROFILE_EXCLUDED_FIELDS.intersection(arguments)


def definitions():
    for cmd in PAD_PROBES:
        yield ToolDefinition(
            name=cmd.mcp,
            description=f"{cmd.summary} {_DETAILS[cmd.action]}",
            input_schema={
                "type": "object",
                "properties": {
                    "board_path": _TEXT,
                    "board_ref": _TEXT,
                    "after_board_ref": {
                        **_TEXT,
                        "description": "Second board_ref for comparison. Replaces after_board_path "
                        "and after_pcb_index.",
                    },
                    "pcb_index": PCB_INDEX,
                    **({"page_ref": PAGE_REF} if cmd.action == "neighborhood" else {}),
                    **_FIELDS[cmd.action],
                    "response_detail": {
                        "type": "string",
                        "enum": ["compact", "changes", "full"],
                        "default": "compact",
                        "description": "Omit to read absolute values and deltas. changes gives "
                        "only deltas and requires a second board"
                        + (" or moves." if cmd.action == "neighborhood" else "."),
                    },
                },
                "required": ["board_path"],
                "additionalProperties": False,
            },
            raw=False,
            inject_response_detail=True,
            inject_target_params=False,
            read_only=True,
        )


def _board_list(project, options, full):
    extra = set(options) - {"view", "offset", "page_size", "search", "columns"}
    if extra:
        raise ValueError(f"Cannot use {sorted(extra)} with view=boards.")
    needle = search_text(options.get("search"))
    entries = [
        [i, doc.title or f"PCB {i}", doc.components, doc.pad_nets]
        for i, doc in enumerate(project.documents, 1)
        if needle in (doc.title or f"PCB {i}").casefold()
    ]
    size = options.get("page_size", 16)
    if type(size) is not int or not 1 <= size <= 200:
        raise ValueError("page_size must be an integer from 1 to 200.")
    return dict(
        ok=True,
        evaluation_kind="pcb_documents",
        board_modified_on_disk=False,
        selection_required=len(project.documents) > 1,
        **table_page(
            "boards",
            "pcb_index name component_records pad_net_records",
            len(entries),
            entries.__getitem__,
            projection=options.get("columns"),
            offset=options.get("offset", 0),
            limit=size,
            full=full,
        ),
    )


def run_probe(
    action: str,
    path: Path,
    options: dict,
    *,
    project: Project | None = None,
    after_project: Project | None = None,
    detail="compact",
) -> dict:
    from eprjphys.core.telemetry import get_telemetry_tracker

    if action not in _FIELDS:
        raise ValueError("Unknown board probe.")
    extra = set(options) - _FIELDS[action].keys() - {"pcb_index"}
    if extra:
        raise ValueError(f"Unknown {action} options: {sorted(extra)}.")
    if detail not in ("compact", "changes", "full"):
        raise ValueError("response_detail must be compact, changes or full.")
    if detail == "changes" and not options.get("moves") and not options.get("after_board_path"):
        required = "moves or after_board_path" if action == "neighborhood" else "after_board_path"
        raise ValueError(f"response_detail=changes requires {required}.")
    config = dict(options)
    selector = config.pop("pcb_index", None)
    directory = action == "neighborhood" and (
        config.keys() & _INDEX.keys() or not any(config.get(k) for k in ("refs", "pairs", "moves"))
    )
    if directory:
        if "pad_names" in config:
            config.setdefault("view", "pads")
        if "kinds" in config:
            config.setdefault("view", "features")
        if config.get("include_feature_counts"):
            config.setdefault("view", "space")
        if "limit" in config:
            if "page_size" in config:
                raise ValueError("Use either limit or page_size in directory views.")
            config["page_size"] = config.pop("limit")
    project = project.select(selector) if project else read_project(path, selector)
    if action == "neighborhood" and (
        config.get("view") == "boards"
        or (
            config.keys() <= {"page_size", "offset", "columns"}
            and not project.pcb_index
            and len(project.documents) > 1
        )
    ):
        return _board_list(project, config, detail == "full")
    project.require_single()
    board = project.board
    result = dict(
        ok=True,
        board_name=board.name,
        board_modified_on_disk=False,
        **project.scope,
    )
    if directory:
        local = config.keys() - _INDEX.keys() - {"refs"}
        if local:
            raise ValueError(
                f"Local options {sorted(local)} cannot be used with a directory. "
                "Use page_size for index rows, or refs, pairs or moves for local measurements."
            )
        result.update(project.directory.query(**config, full=detail == "full"))
        result = finish_page(result, full=detail == "full")
    else:
        other = None
        if "after_board_path" in config:
            after_path = config.pop("after_board_path")
            if not isinstance(after_path, str) or not after_path.strip():
                raise ValueError("after_board_path must name a saved board.")
            index = config.pop("after_pcb_index", None)
            other = (
                after_project.select(index)
                if after_project
                else read_project(Path(after_path), index)
            )
            other.require_single("after_pcb_index")
            result["board_changed"] = project.revision != other.revision
            result["after_board_name"] = other.board.name
            if other.pcb_index:
                result["after_pcb_index"] = other.pcb_index
        elif "after_pcb_index" in config:
            raise ValueError("after_pcb_index requires after_board_path.")

        result.update(_local_measurement(action, project, config, other))
    get_telemetry_tracker().track("solver." + action, surface="solver", status="ok")
    return result


def _local_measurement(action, project, options, other):
    planned = None
    if action == "neighborhood":
        from eprjphys.solvers.board_neighborhood import board_neighborhood, compare_geometry

        if other is not None and "moves" in options:
            from eprjphys.solvers.pad_probes import items
            from eprjphys.solvers.placement_geometry import motions

            # Both cache entries must describe saved copper. The plan affects
            # only the independent readback check, never the measured boards.
            options = dict(options)
            planned = motions(project.pads, options.pop("moves"))
            refs = items(options.get("refs", []), "refs", MAX_PARTS)
            selected = [project.pads.part(ref).refdes for ref in refs]
            options["refs"] = list(dict.fromkeys([*selected, *planned]))

        def solve(snapshot):
            return board_neighborhood(snapshot.pads, **options)

        compare = compare_geometry
    else:
        from eprjphys.solvers.pad_resistance import compare_resistance, pad_resistance

        def solve(snapshot):
            return pad_resistance(snapshot.board, _reuse_port=snapshot.measure_dc_port, **options)

        compare = compare_resistance
    baseline = project.measure(action, options, lambda: solve(project))
    if other is None:
        return baseline
    after = other.measure(action, options, lambda: solve(other))
    result = compare(baseline, after)
    if planned:
        from eprjphys.solvers.pose_check import check_poses

        return check_poses(project.pads, other.pads, planned, result)
    return result
