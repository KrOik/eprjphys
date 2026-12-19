"""Shared MCP and CLI contract for hardware CI evidence and the native EDA panel."""

from __future__ import annotations

import argparse
from pathlib import Path

from eprjphys import naming
from eprjphys.mcp.registry import ToolArgumentError, ToolDefinition
from eprjphys.server.panel import current_bridge
from eprjphys.vcs.report_queries import page, read_gate

TEXT = {"type": "string", "minLength": 1}
FLAG = {"type": "boolean"}
PAGING = {
    "offset": {"type": "integer", "minimum": 0},
    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
}
SAVED = {"board_token": TEXT, "project_uuid": TEXT, "document_uuid": TEXT}
LIVE = {"project_uuid": TEXT, "target_client_id": TEXT, "target_document_uuid": TEXT}
REPORT = {"repo_root": TEXT, "commit_id": TEXT, "report_id": TEXT, "target": TEXT}
WORKSPACES = ["physics", "review", "signoff", "versions", "analytics"]
MEANDER_PARAMS = {
    "pair": TEXT,
    "nets": {"type": "array", "items": TEXT},
    "mode": {"type": "string", "enum": ["intra_pair_bump", "coupled_meander", "single_net"]},
    "style": {"type": "string", "enum": ["arc", "45deg"]},
    "spacing_ratio": {"type": "number", "exclusiveMinimum": 0, "default": 3.5},
    "spacing_mm": {"type": "number", "exclusiveMinimum": 0},
    "min_amplitude_mm": {"type": "number", "exclusiveMinimum": 0, "default": 0.127},
    "max_amplitude_mm": {"type": "number", "exclusiveMinimum": 0},
    "preferred_amplitude_mm": {"type": "number", "exclusiveMinimum": 0},
    "arc_angle_deg": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 360},
    "arc_segments": {"type": "integer", "minimum": 2, "maximum": 64},
    "target_skew_ps": {"type": "number", "minimum": 0},
    "target_delta_mm": {"type": "number", "minimum": 0},
    "acceptable_tolerance_mm": {"type": "number", "minimum": 0, "default": 0.254},
    "preferred_region_mm": {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 4,
        "maxItems": 4,
    },
    "max_edits_per_net": {"type": "integer", "minimum": 1, "default": 1},
    "relocate_gnd_vias": {"type": "boolean", "default": True},
    "allow_via_between_pads": {"type": "boolean", "default": True},
    "avoid_nodes_mm": {
        "type": "array",
        "items": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
        },
    },
    "waive_esd_unrouted": {"type": "boolean", "default": True},
    "include_esd_crystal_fixes": {"type": "boolean", "default": False},
}
ANCHOR_NODE_SCHEMA = {
    "type": "object",
    "properties": {
        "node_id": TEXT,
        "x_mm": {"type": "number"},
        "y_mm": {"type": "number"},
        "layer": TEXT,
        "kind": {"type": "string", "enum": ["portal", "junction", "via_pair"]},
        "heading_deg": {"type": "number"},
        "via_to_layer": TEXT,
    },
    "required": ["node_id", "x_mm", "y_mm", "layer"],
}
SPAN_CONSTRAINT_SCHEMA = {
    "type": "object",
    "properties": {
        "target_impedance_ohm": {"type": "number", "exclusiveMinimum": 0},
        "width_mm": {"type": "number", "exclusiveMinimum": 0},
        "gap_mm": {"type": "number", "exclusiveMinimum": 0},
        "clearance_mm": {"type": "number", "exclusiveMinimum": 0},
        "corner_style": {"type": "string", "enum": ["arc", "45deg"]},
        "tune_allowed": FLAG,
        "lock": FLAG,
        "profile": TEXT,
    },
}
SPAN_SPEC_SCHEMA = {
    "type": "object",
    "properties": {
        "span_id": TEXT,
        "role": {"type": "string", "enum": ["trunk", "branch", "fanout"]},
        "start_endpoint": TEXT,
        "end_endpoint": TEXT,
        "via_anchors": {"type": "array", "items": TEXT},
        "pair": TEXT,
        "nets": {"type": "array", "items": TEXT},
        "constraints": SPAN_CONSTRAINT_SCHEMA,
    },
    "required": ["span_id", "start_endpoint", "end_endpoint"],
}
ANCHOR_PARAMS = {
    "anchors": {"type": "array", "items": ANCHOR_NODE_SCHEMA},
    "spans": {"type": "array", "items": SPAN_SPEC_SCHEMA},
    "pair": TEXT,
    "nets": {"type": "array", "items": TEXT},
    "match_scope": {"type": "string", "enum": ["path_cumulative", "per_span"]},
    "style": {"type": "string", "enum": ["arc", "45deg"]},
    "spacing_ratio": {"type": "number", "exclusiveMinimum": 0, "default": 3.5},
    "min_amplitude_mm": {"type": "number", "exclusiveMinimum": 0, "default": 0.127},
    "acceptable_tolerance_mm": {"type": "number", "minimum": 0, "default": 0.254},
    "relocate_gnd_vias": {"type": "boolean", "default": True},
    "allow_via_between_pads": {"type": "boolean", "default": True},
    "avoid_nodes_mm": {
        "type": "array",
        "items": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
        },
    },
    "waive_esd_unrouted": {"type": "boolean", "default": True},
    "include_esd_crystal_fixes": {"type": "boolean", "default": False},
    "dsn_input_path": TEXT,
    "dsn_output_path": TEXT,
    "ses_input_path": TEXT,
    "run_freerouting": {"type": "boolean", "default": False},
}
FIELDS = {
    "savepoint": {
        "board_path": TEXT, "board_ref": TEXT, "repo_root": TEXT, "expected_head": TEXT,
        "message": TEXT, "target": TEXT, "author": TEXT, "refresh": FLAG,
        **{key: {"type": "object"} for key in (
            "intent", "rule_overrides", "layout_limits", "host_drc", "review"
        )},
    },
    "peers": {},
    "current": LIVE,
    "native": LIVE,
    "mirror": {**LIVE, "gateway_export": TEXT, "document_uuid": TEXT},
    "zoom": {**LIVE, "x_mm": {"type": "number"}, "y_mm": {"type": "number"}},
    "focus": {**LIVE, "workspace": {"type": "string", "enum": WORKSPACES}},
    "thresholds": {**LIVE, "repo_root": TEXT},
    "directory": SAVED,
    "activity": {**SAVED, **PAGING},
    "meander": {
        "board_path": TEXT,
        "board_ref": TEXT,
        **LIVE,
        **MEANDER_PARAMS,
    },
    "equalize": {
        "board_path": TEXT,
        "board_ref": TEXT,
        **LIVE,
        **MEANDER_PARAMS,
        "patch_refs": {"type": "array", "items": TEXT},
        "sync_rules": FLAG,
        "max_retries": {"type": "integer", "minimum": 0, "maximum": 3},
    },
    "anchors": {
        "board_path": TEXT,
        "board_ref": TEXT,
        **LIVE,
        **ANCHOR_PARAMS,
    },
    "orchestrate": {
        "board_path": TEXT,
        "board_ref": TEXT,
        **LIVE,
        **ANCHOR_PARAMS,
        "patch_refs": {"type": "array", "items": TEXT},
        "sync_rules": FLAG,
        "max_retries": {"type": "integer", "minimum": 0, "maximum": 3},
    },
    "scorecard": {**REPORT, "job_id": TEXT},
    "findings": {
        **REPORT,
        "job_id": TEXT,
        **PAGING,
        "stage": TEXT,
        "severity": TEXT,
        "blocking": FLAG,
        "waived": FLAG,
    },
    "regression": {
        **REPORT,
        **PAGING,
        "base_ref": TEXT,
        "base_report_id": TEXT,
        "base_repo_root": TEXT,
    },
}
REQUIRED = {"zoom": ["x_mm", "y_mm"], "focus": ["workspace"]}
REQUIRED["savepoint"] = ["board_path", "repo_root", "message", "expected_head"]
ACTIONS = {c.mcp: c.action for c in naming.LIVE_COMMANDS}


def definitions():
    for cmd in naming.LIVE_COMMANDS:
        yield ToolDefinition(
            name=cmd.mcp,
            description=cmd.summary,
            inject_target_params=False,
            read_only=cmd.action
            not in {"mirror", "zoom", "focus", "native", "savepoint", "equalize", "orchestrate"},
            input_schema={
                "type": "object",
                "properties": FIELDS[cmd.action],
                "required": ["repo_root"]
                if cmd.action == "regression"
                else REQUIRED.get(cmd.action, []),
                "additionalProperties": False,
            },
        )


def _parse_cli_array(item_schema):
    import json

    item_type = (item_schema or {}).get("type", "string") if isinstance(item_schema, dict) else str(item_schema)
    tuple_len = (item_schema or {}).get("minItems") if isinstance(item_schema, dict) else None

    def _parse(raw: str):
        text = raw.strip()
        if text.startswith("["):
            data = json.loads(text)
            if not isinstance(data, list):
                raise argparse.ArgumentTypeError("Expected a JSON array.")
            return data
        if item_type == "object":
            raise argparse.ArgumentTypeError("Expected a JSON array of objects.")
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if item_type == "array":
            nums = [float(p) for p in parts]
            step = int(tuple_len) if tuple_len else 3
            if len(nums) % step != 0:
                raise argparse.ArgumentTypeError(
                    f"Expected a JSON array or multiples of {step} comma-separated numbers."
                )
            return [nums[i : i + step] for i in range(0, len(nums), step)]
        if item_type == "number":
            return [float(p) for p in parts]
        if item_type == "integer":
            return [int(p) for p in parts]
        return parts

    return _parse


def add_parsers(groups):
    import json

    for cmd, tool in zip(naming.LIVE_COMMANDS, definitions(), strict=True):
        parser = groups[cmd.domain].add_parser(cmd.action, help=cmd.summary)
        parser.set_defaults(workbench_tool=cmd.mcp)
        if cmd.action != "regression":
            parser.add_argument("--port", type=int, help="Local shared engine port")
        for name, schema in tool.input_schema["properties"].items():
            options = {"required": name in tool.input_schema["required"], "default": None}
            if schema["type"] == "boolean":
                options["action"] = argparse.BooleanOptionalAction
            elif schema["type"] == "array":
                options["type"] = _parse_cli_array(schema.get("items") or {"type": "string"})
            else:
                options["type"] = {"number": float, "integer": int, "string": str,
                                   "object": json.loads}[schema["type"]]
            if "enum" in schema:
                options["choices"] = schema["enum"]
            parser.add_argument("--" + name.replace("_", "-"), **options)


def _via_engine(name, args, port=None):
    from eprjphys.mcp.stdio_proxy import DEFAULT_DAEMON_PORT, StdioMcpProxy

    proxy = StdioMcpProxy(port=port or DEFAULT_DAEMON_PORT, auto_start=False)
    reply = proxy.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
    )
    if "error" in reply:
        error = reply["error"]
        return {"ok": False, "error": error["message"], **(error.get("data") or {})}
    return reply["result"]["structuredContent"]


def cli(args):
    from eprjphys.mcp.server import dispatch_tool

    name = args.workbench_tool
    fields = {k: getattr(args, k) for k in FIELDS[ACTIONS[name]] if getattr(args, k) is not None}
    if getattr(args, "port", None) and (
        not fields.get("repo_root") or ACTIONS[name] == "savepoint"
    ):
        return _via_engine(name, fields, args.port)
    return dispatch_tool(name, fields)


def _identity(entry):
    return {
        "board_token": entry.board_token,
        "document_uuid": entry.document_uuid,
        "project_uuid": entry.project_uuid,
        "filename": entry.filename,
        "geometry_hash": entry.geometry_hash,
    }


def _cached(server, args):
    if not args.get("board_token") and not (args.get("project_uuid") and args.get("document_uuid")):
        raise ToolArgumentError("Supply board_token or both project_uuid and document_uuid.")
    entry = server.board_cache.latest(**{k: args.get(k) for k in SAVED})
    if entry is None:
        raise ToolArgumentError(
            "No synchronized PCB matches this selection.", code="BOARD_NOT_FOUND"
        )
    return entry


def _directory(entry):
    from eprjphys.mcp.server import _mint_or_reuse_board_handle, run_vcs_status
    from eprjphys.server.http_bridge import _canonical_upload_digest
    from eprjphys.vcs.archive import read_board_bytes

    if not entry.managed_workspace_root or not entry.managed_board_path:
        raise ValueError(entry.workspace_error or "No managed workspace.")
    path = Path(entry.managed_board_path)
    content = entry.raw_bytes
    if not content or _canonical_upload_digest(read_board_bytes(path)) != _canonical_upload_digest(
        content
    ):
        raise ToolArgumentError(
            "The workspace has a newer PCB. Synchronize again.", code="STALE_BOARD"
        )
    status = run_vcs_status(repo_root=entry.managed_workspace_root, board_path=path)
    return {
        **_identity(entry),
        "board_path": str(path),
        "repo_root": entry.managed_workspace_root,
        "board_ref": _mint_or_reuse_board_handle(path, board_name=entry.filename),
        "status": status,
    }


def bound_board(args):
    server = current_bridge()
    if server is None:
        raise ToolArgumentError("Live targets require the shared engine tunnel.")
    peer, _, _ = server.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    for panel in server.panel_mailbox.peers(server.lease_manager):
        if panel["client_id"] == peer.client_id and panel["board_token"]:
            entry = _cached(server, panel)
            return _directory(entry)["board_path"]
    raise ToolArgumentError("Synchronize the selected PCB with workbench mirror first.")


def _job(server, action, args):
    import copy

    from eprjphys.core.vault_crypto import vault_key_fingerprint
    from eprjphys.vcs.report_queries import finding_page

    if any(k in args for k in REPORT):
        raise ToolArgumentError("Use either job_id or an archived report selector.")
    with server._ci_jobs_lock:
        job = server.ci_jobs.get(args["job_id"])
        if not job or job["vault"] != vault_key_fingerprint():
            raise ToolArgumentError("Unknown or expired CI job.", code="JOB_NOT_FOUND")
        data = copy.deepcopy(job.get("report") or job["progress"])
        result = {
            "ok": True,
            "job_id": args["job_id"],
            "job_status": job["status"],
            "complete": job.get("report") is not None,
            "job_error": job.get("error"),
        }
    if action == "findings":
        return {**result, **finding_page(data, args)}
    return {**result, **{k: v for k, v in data.items() if k not in ("findings", "waived_findings")}}


def _gateway_export(server, args):
    from eprjphys.server.http_bridge import _inspect_board_bytes

    if (
        not server.is_loopback_bound
        or not args.get("project_uuid")
        or not args.get("document_uuid")
    ):
        raise ToolArgumentError("Local gateway export requires project_uuid and document_uuid.")
    if args.get("target_client_id") or args.get("target_document_uuid"):
        raise ToolArgumentError("Do not mix a saved gateway export with live panel selectors.")
    path = Path(args["gateway_export"])
    if not path.is_absolute() or path.suffix.lower() != ".epro2" or not path.is_file():
        raise ToolArgumentError("Use an absolute path to a single-PCB .epro2 export.")
    if path.stat().st_size > server.max_body_bytes:
        raise ToolArgumentError("Export exceeds the bridge size limit.")
    result = _inspect_board_bytes(
        server.board_cache,
        path.read_bytes(),
        path.name,
        project_uuid=args["project_uuid"],
        document_uuid=args["document_uuid"],
        defer_baseline=True,
        verify_document=True,
    )
    return {"ok": True, **_directory(_cached(server, {"board_token": result["board_token"]}))}


def _build_meander_config(args, *, extra_keepouts_mm=()):
    import inspect

    from eprjphys.patching.meander_planner import MeanderConfig

    region_raw = args.get("preferred_region_mm")
    region = tuple(float(v) for v in region_raw) if region_raw is not None else None
    nets_raw = args.get("nets")
    nets = tuple(str(n) for n in nets_raw) if nets_raw else ()
    avoid_raw = args.get("avoid_nodes_mm") or ()
    avoid_nodes = tuple((float(n[0]), float(n[1]), float(n[2])) for n in avoid_raw)
    cfg_kwargs = {
        "nets": nets,
        "pair": args.get("pair"),
        "mode": args.get("mode") or "intra_pair_bump",
        "style": args.get("style") or "arc",
        "spacing_ratio": (
            float(args["spacing_ratio"]) if args.get("spacing_ratio") is not None else 3.5
        ),
        "spacing_mm": float(args["spacing_mm"]) if args.get("spacing_mm") is not None else None,
        "min_amplitude_mm": (
            float(args["min_amplitude_mm"]) if args.get("min_amplitude_mm") is not None else 0.127
        ),
        "max_amplitude_mm": (
            float(args["max_amplitude_mm"]) if args.get("max_amplitude_mm") is not None else None
        ),
        "preferred_amplitude_mm": (
            float(args["preferred_amplitude_mm"])
            if args.get("preferred_amplitude_mm") is not None
            else None
        ),
        "arc_angle_deg": (
            float(args["arc_angle_deg"]) if args.get("arc_angle_deg") is not None else 90.0
        ),
        "arc_segments": int(args["arc_segments"]) if args.get("arc_segments") is not None else 8,
        "target_skew_ps": (
            float(args["target_skew_ps"]) if args.get("target_skew_ps") is not None else None
        ),
        "target_delta_mm": (
            float(args["target_delta_mm"]) if args.get("target_delta_mm") is not None else None
        ),
        "acceptable_tolerance_mm": (
            float(args["acceptable_tolerance_mm"])
            if args.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "preferred_region_mm": region,
        "extra_keepouts_mm": tuple(extra_keepouts_mm),
        "max_edits_per_net": (
            int(args["max_edits_per_net"]) if args.get("max_edits_per_net") is not None else 1
        ),
        "relocate_gnd_vias": (
            bool(args["relocate_gnd_vias"]) if args.get("relocate_gnd_vias") is not None else True
        ),
        "allow_via_between_pads": (
            bool(args["allow_via_between_pads"])
            if args.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": avoid_nodes,
    }
    accepted = set(inspect.signature(MeanderConfig).parameters)
    return MeanderConfig(**{k: v for k, v in cfg_kwargs.items() if k in accepted})


def _meander_patch_to_native_mil(patch_dict):
    kind = str(patch_dict.get("kind") or "meander_trace").strip().lower()
    params = patch_dict.get("params") if isinstance(patch_dict.get("params"), dict) else {}
    mm_to_mil = 1.0 / 0.0254

    if kind == "move_stitching_via":
        from_mm = patch_dict.get("from_mm") or params.get("from_mm")
        to_mm = patch_dict.get("to_mm") if "to_mm" in patch_dict else params.get("to_mm")
        drill_mm = patch_dict.get("drill_mm") if patch_dict.get("drill_mm") is not None else params.get("drill_mm")
        pad_mm = patch_dict.get("pad_mm") if patch_dict.get("pad_mm") is not None else params.get("pad_mm")
        out = {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "GND",
            "layer": patch_dict.get("layer"),
            "action": patch_dict.get("action") or params.get("action") or ("move" if to_mm else "delete"),
        }
        if patch_dict.get("from_mil") is not None:
            out["from_mil"] = list(patch_dict["from_mil"])
        elif from_mm is not None:
            out["from_mil"] = [round(float(v) * mm_to_mil, 4) for v in from_mm[:2]]
        if patch_dict.get("to_mil") is not None:
            out["to_mil"] = list(patch_dict["to_mil"])
        elif to_mm is not None:
            out["to_mil"] = [round(float(v) * mm_to_mil, 4) for v in to_mm[:2]]
        else:
            out["to_mil"] = None
        if drill_mm is not None:
            out["hole_mil"] = round(float(drill_mm) * mm_to_mil, 4)
        if pad_mm is not None:
            out["diameter_mil"] = round(float(pad_mm) * mm_to_mil, 4)
        return out

    if kind == "add_keepout_region":
        poly_mm = patch_dict.get("polygon_mm") or params.get("polygon_mm") or []
        rm_vias_mm = patch_dict.get("remove_vias_mm") or params.get("remove_vias_mm") or []
        out = {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or "",
            "layer": patch_dict.get("layer"),
            "refdes": patch_dict.get("refdes") or params.get("refdes") or "",
            "layers": list(patch_dict.get("layers") or params.get("layers") or []),
            "prohibit_types": list(
                patch_dict.get("prohibit_types")
                or params.get("prohibit_types")
                or ["copper_pour", "via"]
            ),
            "polygon_mil": (
                [list(pt) for pt in patch_dict["polygon_mil"]]
                if patch_dict.get("polygon_mil")
                else [[round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)] for pt in poly_mm]
            ),
            "remove_vias_mil": (
                [list(pt) for pt in patch_dict["remove_vias_mil"]]
                if patch_dict.get("remove_vias_mil")
                else [[round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)] for pt in rm_vias_mm]
            ),
        }
        return out

    if kind == "split_esd_bypass":
        segs_mm = patch_dict.get("segments_mm") or params.get("segments_mm") or []
        return {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "",
            "layer": patch_dict.get("layer") or params.get("layer"),
            "refdes": patch_dict.get("refdes") or params.get("refdes") or "",
            "segments_mil": (
                [list(s) for s in patch_dict["segments_mil"]]
                if patch_dict.get("segments_mil")
                else [[round(float(v) * mm_to_mil, 4) for v in seg] for seg in segs_mm]
            ),
        }

    if kind == "add_teardrop_pour":
        poly_mm = patch_dict.get("polygon_mm") or params.get("polygon_mm") or []
        lines_mm = patch_dict.get("lines_mm") or params.get("lines_mm") or []
        return {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "",
            "layer": patch_dict.get("layer") or params.get("layer"),
            "pad_ref": patch_dict.get("pad_ref") or params.get("pad_ref") or "",
            "polygon_mil": (
                [list(pt) for pt in patch_dict["polygon_mil"]]
                if patch_dict.get("polygon_mil")
                else [[round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)] for pt in poly_mm]
            ),
            "lines_mil": (
                [list(seg) for seg in patch_dict["lines_mil"]]
                if patch_dict.get("lines_mil")
                else [[round(float(v) * mm_to_mil, 4) for v in seg] for seg in lines_mm]
            ),
        }

    if kind == "route_anchor_span":
        return _anchor_span_patch_to_native_mil(patch_dict)

    if kind != "meander_trace":
        return dict(patch_dict)

    raw_edits = patch_dict.get("meander_edits") or params.get("meander_edits") or []
    mil_edits = []
    for edit in raw_edits:
        if not isinstance(edit, dict):
            continue
        if "original_mil" in edit:
            orig_mil = list(edit["original_mil"])
        elif "original_mm" in edit:
            orig_mil = [round(float(v) * mm_to_mil, 4) for v in edit["original_mm"]]
        else:
            continue
        if "lines_mil" in edit:
            lines_mil = [list(seg) for seg in edit["lines_mil"]]
        else:
            lines_mil = [
                [round(float(v) * mm_to_mil, 4) for v in seg]
                for seg in edit.get("lines_mm", [])
            ]
        if "arcs_mil" in edit:
            arcs_mil = [list(arc) for arc in edit["arcs_mil"]]
        else:
            arcs_mil = [
                [
                    round(float(arc[0]) * mm_to_mil, 4),
                    round(float(arc[1]) * mm_to_mil, 4),
                    round(float(arc[2]) * mm_to_mil, 4),
                    round(float(arc[3]) * mm_to_mil, 4),
                    float(arc[4]),
                    round(float(arc[5]) * mm_to_mil, 4),
                ]
                for arc in edit.get("arcs_mm", [])
            ]
        mil_edits.append(
            {
                "net": edit.get("net") or patch_dict.get("net"),
                "layer": edit.get("layer") or patch_dict.get("layer"),
                "original_mil": orig_mil,
                "lines_mil": lines_mil,
                "arcs_mil": arcs_mil,
            }
        )
    out = {
        "patch_id": patch_dict.get("patch_id"),
        "kind": "meander_trace",
        "net": patch_dict.get("net"),
        "layer": patch_dict.get("layer"),
        "meander_edits": mil_edits,
    }
    raw_lock = patch_dict.get("lock") if "lock" in patch_dict else params.get("lock")
    if raw_lock is not None:
        out["lock"] = bool(raw_lock)
    if len(mil_edits) == 1:
        out["original_mil"] = mil_edits[0]["original_mil"]
        out["lines_mil"] = mil_edits[0]["lines_mil"]
        out["arcs_mil"] = mil_edits[0]["arcs_mil"]
    return out


def _layer_name_to_id(layer):
    import re

    if layer is None:
        return None
    if isinstance(layer, (int, float)) and not isinstance(layer, bool):
        return int(layer)
    low = str(layer).strip().lower()
    if not low:
        return None
    if low.isdigit():
        return int(low)
    if low in {"top", "toplayer", "top_layer", "f.cu"}:
        return 1
    if low in {"bottom", "bottomlayer", "bottom_layer", "b.cu"}:
        return 2
    if low in {"top_silk", "top_silkscreen", "topsilk", "topsilkscreen", "f.silks", "f.silkscreen"}:
        return 3
    if low in {
        "bottom_silk",
        "bottom_silkscreen",
        "bottomsilk",
        "bottomsilkscreen",
        "b.silks",
        "b.silkscreen",
    }:
        return 4
    match = re.search(r"inner\s*_?(\d+)", low)
    if match:
        return 14 + int(match.group(1))
    return None


def _anchor_span_patch_to_native_mil(patch_dict):
    kind = str(patch_dict.get("kind") or "route_anchor_span").strip().lower()
    if kind != "route_anchor_span":
        return _meander_patch_to_native_mil(patch_dict)

    params = patch_dict.get("params") if isinstance(patch_dict.get("params"), dict) else {}
    mm_to_mil = 1.0 / 0.0254

    raw_lock = patch_dict.get("lock") if "lock" in patch_dict else params.get("lock")
    lock = True if raw_lock is None else bool(raw_lock)
    raw_replace = (
        patch_dict.get("replace_existing_span")
        if "replace_existing_span" in patch_dict
        else params.get("replace_existing_span")
    )
    replace_existing = bool(raw_replace) if raw_replace is not None else False

    span_id = str(patch_dict.get("span_id") or params.get("span_id") or "")
    role = str(patch_dict.get("role") or params.get("role") or "trunk")

    old_segs_mil = patch_dict.get("old_segments_mil") or params.get("old_segments_mil")
    if old_segs_mil is not None:
        old_segments_mil = [list(seg) for seg in old_segs_mil]
    else:
        old_segs_mm = patch_dict.get("old_segments_mm") or params.get("old_segments_mm") or []
        old_segments_mil = [
            [round(float(v) * mm_to_mil, 4) for v in seg[:4]]
            for seg in old_segs_mm
            if isinstance(seg, (list, tuple)) and len(seg) >= 4
        ]

    raw_tracks_mil = patch_dict.get("tracks_mil") or params.get("tracks_mil")
    raw_tracks_mm = patch_dict.get("tracks_mm") or params.get("tracks_mm") or []
    tracks_mil = []
    if raw_tracks_mil is not None:
        for tr in raw_tracks_mil:
            if not isinstance(tr, dict):
                continue
            item = dict(tr)
            if "layerId" not in item and item.get("layer") is not None:
                lid = _layer_name_to_id(item.get("layer"))
                if lid is not None:
                    item["layerId"] = lid
            tracks_mil.append(item)
    else:
        for tr in raw_tracks_mm:
            if not isinstance(tr, dict):
                continue
            layer = tr.get("layer") or patch_dict.get("layer") or "TopLayer"
            lid = tr.get("layerId") if tr.get("layerId") is not None else tr.get("layer_id")
            if lid is None:
                lid = _layer_name_to_id(layer)
            width_mil = (
                round(float(tr["width_mil"]), 4)
                if tr.get("width_mil") is not None
                else round(float(tr.get("width_mm", 0.2)) * mm_to_mil, 4)
            )
            lines_mil = (
                [list(seg) for seg in tr["lines_mil"]]
                if tr.get("lines_mil") is not None
                else [
                    [round(float(v) * mm_to_mil, 4) for v in seg[:4]]
                    for seg in tr.get("lines_mm", [])
                    if isinstance(seg, (list, tuple)) and len(seg) >= 4
                ]
            )
            if tr.get("arcs_mil") is not None:
                arcs_mil = [list(arc) for arc in tr["arcs_mil"]]
            else:
                arcs_mil = []
                for arc in tr.get("arcs_mm", []):
                    if not isinstance(arc, (list, tuple)) or len(arc) < 5:
                        continue
                    conv = [
                        round(float(arc[0]) * mm_to_mil, 4),
                        round(float(arc[1]) * mm_to_mil, 4),
                        round(float(arc[2]) * mm_to_mil, 4),
                        round(float(arc[3]) * mm_to_mil, 4),
                        float(arc[4]),
                    ]
                    if len(arc) >= 6:
                        conv.append(round(float(arc[5]) * mm_to_mil, 4))
                    arcs_mil.append(conv)
            entry = {
                "net": str(tr.get("net") or patch_dict.get("net") or ""),
                "layer": layer,
                "width_mil": width_mil,
                "lines_mil": lines_mil,
                "arcs_mil": arcs_mil,
            }
            if lid is not None:
                entry["layerId"] = int(lid)
            tracks_mil.append(entry)

    raw_vias_mil = patch_dict.get("vias_mil") or params.get("vias_mil")
    raw_vias_mm = patch_dict.get("vias_mm") or params.get("vias_mm") or []
    vias_mil = []
    if raw_vias_mil is not None:
        for via in raw_vias_mil:
            if not isinstance(via, dict):
                continue
            item = dict(via)
            if "startLayerId" not in item and item.get("start_layer") is not None:
                slid = _layer_name_to_id(item.get("start_layer"))
                if slid is not None:
                    item["startLayerId"] = slid
            if "endLayerId" not in item and item.get("end_layer") is not None:
                elid = _layer_name_to_id(item.get("end_layer"))
                if elid is not None:
                    item["endLayerId"] = elid
            vias_mil.append(item)
    else:
        for via in raw_vias_mm:
            if not isinstance(via, dict):
                continue
            start_layer = via.get("start_layer") or "TopLayer"
            end_layer = via.get("end_layer") or "BottomLayer"
            slid = (
                via.get("startLayerId")
                if via.get("startLayerId") is not None
                else via.get("start_layer_id")
            )
            if slid is None:
                slid = _layer_name_to_id(start_layer)
            elid = (
                via.get("endLayerId")
                if via.get("endLayerId") is not None
                else via.get("end_layer_id")
            )
            if elid is None:
                elid = _layer_name_to_id(end_layer)
            entry = {
                "net": str(via.get("net") or patch_dict.get("net") or ""),
                "x_mil": round(float(via["x_mm"]) * mm_to_mil, 4),
                "y_mil": round(float(via["y_mm"]) * mm_to_mil, 4),
                "drill_mil": round(float(via.get("drill_mm", 0.3)) * mm_to_mil, 4),
                "pad_mil": round(float(via.get("pad_mm", 0.6)) * mm_to_mil, 4),
                "start_layer": start_layer,
                "end_layer": end_layer,
            }
            if slid is not None:
                entry["startLayerId"] = int(slid)
            if elid is not None:
                entry["endLayerId"] = int(elid)
            vias_mil.append(entry)

    out = {
        "patch_id": patch_dict.get("patch_id"),
        "kind": "route_anchor_span",
        "span_id": span_id,
        "role": role,
        "net": patch_dict.get("net") or params.get("net"),
        "layer": patch_dict.get("layer") or params.get("layer"),
        "lock": lock,
        "replace_existing_span": replace_existing,
        "tracks_mil": tracks_mil,
        "vias_mil": vias_mil,
    }
    if old_segments_mil:
        out["old_segments_mil"] = old_segments_mil
    return out


def _extract_conflict_keepouts_mm(samples, *, radius_mm=0.5):
    keepouts = []
    for sample in samples or ():
        x_mm = y_mm = None
        if isinstance(sample, dict):
            if "x_mm" in sample and "y_mm" in sample:
                x_mm, y_mm = float(sample["x_mm"]), float(sample["y_mm"])
            elif "x_mil" in sample and "y_mil" in sample:
                x_mm, y_mm = float(sample["x_mil"]) * 0.0254, float(sample["y_mil"]) * 0.0254
            elif "x" in sample and "y" in sample:
                x_mm, y_mm = float(sample["x"]) * 0.0254, float(sample["y"]) * 0.0254
        elif isinstance(sample, str):
            parts = sample.split("|")
            if len(parts) >= 5:
                try:
                    x_mm = float(parts[-2]) * 0.0254
                    y_mm = float(parts[-1]) * 0.0254
                except ValueError:
                    x_mm = y_mm = None
        if x_mm is not None and y_mm is not None:
            keepouts.append((round(x_mm, 4), round(y_mm, 4), float(radius_mm)))
    return keepouts


def _extract_esd_pin_pairs_payload(board):
    pairs = []
    try:
        from eprjphys.solvers import diff_geometry_rules as dgr

        if hasattr(dgr, "detect_flow_through_esd_pairs"):
            pairs = list(dgr.detect_flow_through_esd_pairs(board) or ())
    except Exception:
        pairs = []
    if not pairs:
        try:
            from eprjphys.patching import meander_planner as mp

            if hasattr(mp, "_detect_esd_pin_pairs"):
                pairs = list(mp._detect_esd_pin_pairs(board) or ())
        except Exception:
            pairs = []
    mm_to_mil = 1.0 / 0.0254
    mm_items = []
    mil_items = []
    for ep in pairs:
        refdes = str(getattr(ep, "refdes", "") or "")
        net = str(getattr(ep, "net", "") or "")
        pin_a = str(getattr(ep, "pin_a", "") or "")
        pin_b = str(getattr(ep, "pin_b", "") or "")
        pad_a = tuple(float(v) for v in getattr(ep, "pad_a_mm", (0.0, 0.0)))
        pad_b = tuple(float(v) for v in getattr(ep, "pad_b_mm", (0.0, 0.0)))
        bbox = tuple(
            float(v)
            for v in (
                getattr(ep, "bbox_mm", None)
                or (
                    min(pad_a[0], pad_b[0]),
                    min(pad_a[1], pad_b[1]),
                    max(pad_a[0], pad_b[0]),
                    max(pad_a[1], pad_b[1]),
                )
            )
        )
        mm_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mm": [round(pad_a[0], 4), round(pad_a[1], 4)],
                "pad_b_mm": [round(pad_b[0], 4), round(pad_b[1], 4)],
                "bbox_mm": [round(v, 4) for v in bbox],
            }
        )
        mil_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mil": [round(pad_a[0] * mm_to_mil, 4), round(pad_a[1] * mm_to_mil, 4)],
                "pad_b_mil": [round(pad_b[0] * mm_to_mil, 4), round(pad_b[1] * mm_to_mil, 4)],
                "bbox_mil": [round(v * mm_to_mil, 4) for v in bbox],
            }
        )
    return mm_items, mil_items


def _plan_with_optional_esd_xtal_fixes(board, args, *, extra_keepouts_mm=()):
    from eprjphys.patching import meander_planner as mp
    from eprjphys.patching.virtual_apply import apply_patches_to_geometry

    include_fixes = bool(args.get("include_esd_crystal_fixes", False))
    fix_patches = []
    planning_board = board
    if include_fixes and hasattr(mp, "plan_esd_and_crystal_fixes"):
        fix_patches = list(mp.plan_esd_and_crystal_fixes(board) or ())
        if fix_patches:
            applied_res = apply_patches_to_geometry(board, fix_patches)
            planning_board = applied_res[0] if isinstance(applied_res, tuple) else applied_res
    plan = mp.plan_meander(
        planning_board,
        _build_meander_config(args, extra_keepouts_mm=extra_keepouts_mm),
    )
    out = plan.to_compact_dict()
    if fix_patches:
        fix_dicts = [p.to_compact_dict() for p in fix_patches]
        existing_ids = {p.get("patch_id") for p in fix_dicts if p.get("patch_id")}
        merged = fix_dicts + [
            p for p in out.get("patches", []) if p.get("patch_id") not in existing_ids
        ]
        out["patches"] = merged
        out["esd_crystal_fix_count"] = len(fix_dicts)
    return plan, out, fix_patches


def _run_meander(args):
    from eprjphys.mcp.server import _mint_or_reuse_board_handle, _mint_patch_handles
    from eprjphys.pipeline import load_board_cached

    board_path = args.get("board_path")
    if not board_path and (args.get("target_client_id") or args.get("target_document_uuid")):
        board_path = bound_board(args)
    if not board_path:
        raise ToolArgumentError("Provide board_path, board_ref, or a live panel target.")
    path = Path(board_path)
    board = load_board_cached(path)
    _, out, _ = _plan_with_optional_esd_xtal_fixes(board, args)
    waive_esd = bool(args.get("waive_esd_unrouted", True))
    esd_mm, _ = _extract_esd_pin_pairs_payload(board)
    board_ref = _mint_or_reuse_board_handle(path, board_name=board.name or path.name)
    patch_refs = _mint_patch_handles(board_ref, out.get("patches", []))
    res = {
        "ok": True,
        "board_ref": board_ref,
        "patch_refs": patch_refs,
        "waive_esd_unrouted": waive_esd,
        **out,
    }
    if esd_mm:
        res["esd_pin_pairs_mm"] = esd_mm
    return res


def _run_equalize(server, args):
    from eprjphys.mcp.server import _HANDLE_STORE
    from eprjphys.pipeline import load_board_cached

    peer, _, _ = server.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    sync_rules = args.get("sync_rules", True)
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    waive_esd_unrouted = bool(args.get("waive_esd_unrouted", True))

    board_path = args.get("board_path")
    board = None
    patch_dicts = []
    diff_pairs = []
    equal_groups = []
    plan_dict = None
    extra_keepouts: list[tuple[float, float, float]] = []

    if args.get("patch_refs"):
        for ref in args["patch_refs"]:
            rec = _HANDLE_STORE.resolve(ref, expected_prefix="p")
            patch_dicts.append(rec.payload["patch"])
            if not board_path and rec.payload.get("board_path"):
                board_path = rec.payload["board_path"]
        if board_path and Path(board_path).is_file():
            board = load_board_cached(Path(board_path))
            if args.get("include_esd_crystal_fixes"):
                from eprjphys.patching import meander_planner as mp

                if hasattr(mp, "plan_esd_and_crystal_fixes"):
                    fix_dicts = [p.to_compact_dict() for p in (mp.plan_esd_and_crystal_fixes(board) or ())]
                    seen_ids = {p.get("patch_id") for p in patch_dicts if p.get("patch_id")}
                    patch_dicts = [p for p in fix_dicts if p.get("patch_id") not in seen_ids] + patch_dicts
        nets_in_patches = sorted(
            {
                str(p.get("net"))
                for p in patch_dicts
                if p.get("net") and str(p.get("kind") or "meander_trace") == "meander_trace"
            }
        )
        if args.get("pair") and len(nets_in_patches) == 2:
            diff_pairs = [
                {
                    "name": str(args["pair"]),
                    "positive_net": nets_in_patches[0],
                    "negative_net": nets_in_patches[1],
                }
            ]
        if len(nets_in_patches) >= 2:
            equal_groups = [
                {
                    "name": str(args.get("pair") or "EPRJPHYS_EQ"),
                    "nets": nets_in_patches,
                }
            ]
    else:
        if not board_path:
            board_path = bound_board(args)
        board = load_board_cached(Path(board_path))
        plan, plan_dict, fix_patches = _plan_with_optional_esd_xtal_fixes(board, args)
        diff_pairs = list(plan.diff_pairs)
        equal_groups = list(plan.equal_groups)
        patch_dicts = list(plan_dict.get("patches", []))
        if plan.status == "blocked" and not fix_patches:
            return {
                "ok": False,
                "status": "blocked",
                "error": plan.blocked_reason or "Meander planning blocked.",
                "plan": plan_dict,
            }

    _, esd_pin_pairs_mil = _extract_esd_pin_pairs_payload(board) if (board is not None and waive_esd_unrouted) else ([], [])

    reply = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        native_patches = [_meander_patch_to_native_mil(p) for p in patch_dicts]
        ask_args = {
            **args,
            "patches": native_patches,
            "sync_rules": bool(sync_rules) if attempt == 0 else False,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        reply = server.panel_mailbox.ask(peer, "equalize", ask_args)
        if not reply.get("ok"):
            break
        if (
            reply.get("rolledBack")
            and reply.get("newErrorSamples")
            and attempt < max_retries
            and board_path
        ):
            new_keepouts = _extract_conflict_keepouts_mm(reply.get("newErrorSamples"))
            if new_keepouts:
                extra_keepouts.extend(new_keepouts)
                board = load_board_cached(Path(board_path))
                retry_args = dict(args)
                if not retry_args.get("pair") and not retry_args.get("nets") and patch_dicts:
                    retry_nets = sorted(
                        {
                            str(p.get("net"))
                            for p in patch_dicts
                            if p.get("net") and str(p.get("kind") or "meander_trace") == "meander_trace"
                        }
                    )
                    if retry_nets:
                        retry_args["nets"] = retry_nets
                plan, plan_dict, fix_patches = _plan_with_optional_esd_xtal_fixes(
                    board,
                    retry_args,
                    extra_keepouts_mm=extra_keepouts,
                )
                if plan.patches or fix_patches:
                    patch_dicts = list(plan_dict.get("patches", []))
                    continue
        break

    reply = reply or {"ok": False, "error": "No reply from panel."}
    ok = bool(reply.get("committed")) if patch_dicts else bool(reply.get("ok"))
    result = {
        **reply,
        "ok": ok,
        "attempts": attempts,
        "extra_keepouts_mm": [list(k) for k in extra_keepouts],
    }
    if plan_dict is not None:
        result["plan"] = plan_dict
    return result


def _build_anchor_route_config(args, *, extra_keepouts_mm=()):
    import inspect

    from eprjphys.patching import anchor_router as ar

    payload = dict(args)
    if extra_keepouts_mm:
        existing = list(payload.get("extra_keepouts_mm") or ())
        payload["extra_keepouts_mm"] = existing + [list(k) for k in extra_keepouts_mm]
    if hasattr(ar, "anchor_route_config_from_dict"):
        return ar.anchor_route_config_from_dict(payload)

    anchor_fields = set(inspect.signature(ar.AnchorNode).parameters)
    constraint_fields = set(inspect.signature(ar.SpanConstraint).parameters)
    span_fields = set(inspect.signature(ar.SpanSpec).parameters)
    cfg_fields = set(inspect.signature(ar.AnchorRouteConfig).parameters)

    anchors = tuple(
        ar.AnchorNode(**{k: v for k, v in a.items() if k in anchor_fields})
        for a in (payload.get("anchors") or ())
        if isinstance(a, dict)
    )
    spans = []
    for sp in payload.get("spans") or ():
        if not isinstance(sp, dict):
            continue
        sp_copy = dict(sp)
        raw_c = sp_copy.get("constraints")
        if isinstance(raw_c, dict):
            sp_copy["constraints"] = ar.SpanConstraint(
                **{k: v for k, v in raw_c.items() if k in constraint_fields}
            )
        if "via_anchors" in sp_copy and isinstance(sp_copy["via_anchors"], list):
            sp_copy["via_anchors"] = tuple(str(v) for v in sp_copy["via_anchors"])
        if "nets" in sp_copy and isinstance(sp_copy["nets"], list):
            sp_copy["nets"] = tuple(str(v) for v in sp_copy["nets"])
        spans.append(ar.SpanSpec(**{k: v for k, v in sp_copy.items() if k in span_fields}))

    cfg_kwargs = {
        "anchors": anchors,
        "spans": tuple(spans),
        "pair": payload.get("pair"),
        "nets": tuple(str(n) for n in (payload.get("nets") or ())),
        "match_scope": payload.get("match_scope") or "path_cumulative",
        "style": payload.get("style") or "arc",
        "spacing_ratio": (
            float(payload["spacing_ratio"]) if payload.get("spacing_ratio") is not None else 3.5
        ),
        "min_amplitude_mm": (
            float(payload["min_amplitude_mm"])
            if payload.get("min_amplitude_mm") is not None
            else 0.127
        ),
        "acceptable_tolerance_mm": (
            float(payload["acceptable_tolerance_mm"])
            if payload.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "relocate_gnd_vias": (
            bool(payload["relocate_gnd_vias"])
            if payload.get("relocate_gnd_vias") is not None
            else True
        ),
        "allow_via_between_pads": (
            bool(payload["allow_via_between_pads"])
            if payload.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": tuple(
            (float(n[0]), float(n[1]), float(n[2])) for n in (payload.get("avoid_nodes_mm") or ())
        ),
        "include_esd_crystal_fixes": bool(payload.get("include_esd_crystal_fixes", False)),
        "extra_keepouts_mm": tuple(
            (float(k[0]), float(k[1]), float(k[2]))
            for k in (payload.get("extra_keepouts_mm") or ())
        ),
    }
    return ar.AnchorRouteConfig(**{k: v for k, v in cfg_kwargs.items() if k in cfg_fields})


def _collect_locked_copper_from_patches(patch_dicts):
    locked_tracks = []
    locked_vias = []
    routed_nets = set()
    for p in patch_dicts or ():
        if not isinstance(p, dict):
            continue
        if str(p.get("kind") or "").strip().lower() != "route_anchor_span":
            continue
        params = p.get("params") if isinstance(p.get("params"), dict) else {}
        raw_lock = p.get("lock") if "lock" in p else params.get("lock")
        if raw_lock is False:
            continue
        for tr in p.get("tracks_mm") or params.get("tracks_mm") or ():
            if isinstance(tr, dict):
                locked_tracks.append(dict(tr))
                if tr.get("net"):
                    routed_nets.add(str(tr["net"]))
        for via in p.get("vias_mm") or params.get("vias_mm") or ():
            if isinstance(via, dict):
                locked_vias.append(dict(via))
                if via.get("net"):
                    routed_nets.add(str(via["net"]))
    return locked_tracks, locked_vias, sorted(routed_nets)


def _plan_anchor_routes_with_optional_dsn(board, args, *, extra_keepouts_mm=()):
    import inspect

    from eprjphys.patching import anchor_router as ar

    cfg = _build_anchor_route_config(args, extra_keepouts_mm=extra_keepouts_mm)
    plan = ar.plan_anchor_routes(board, cfg)
    out = plan.to_compact_dict() if hasattr(plan, "to_compact_dict") else dict(plan)
    out.pop("gateway_ops", None)

    patches = list(out.get("patches", []))
    dsn_in = args.get("dsn_input_path")
    dsn_out = args.get("dsn_output_path")
    ses_in = args.get("ses_input_path")
    run_fr = bool(args.get("run_freerouting", False))

    if dsn_in or ses_in or run_fr:
        from eprjphys.patching import dsn_orchestrator as dsn_mod

        dsn_summary = {}
        split_net_map = None
        virtual_pad_ids = ()
        compiled_dsn_path = None

        if dsn_in:
            dsn_path = Path(dsn_in)
            if not dsn_path.is_file():
                raise ToolArgumentError(f"DSN input file not found: {dsn_path}")
            dsn_text = dsn_path.read_text(encoding="utf-8", errors="replace")
            locked_tracks, locked_vias, routed_nets = _collect_locked_copper_from_patches(patches)
            esd_mm, _ = _extract_esd_pin_pairs_payload(board)
            exclude_nets = sorted(
                set(routed_nets) | {item["net"] for item in esd_mm if item.get("net")}
            )
            virtual_anchors = [
                a
                for a in (args.get("anchors") or ())
                if isinstance(a, dict) and a.get("kind") in {"junction", "portal"}
            ]
            split_spans = [
                s
                for s in (args.get("spans") or ())
                if isinstance(s, dict) and not s.get("pair")
            ]
            compile_sig = set(inspect.signature(dsn_mod.compile_controlled_dsn).parameters)
            compile_kwargs = {
                "locked_tracks": locked_tracks,
                "locked_vias": locked_vias,
                "exclude_nets": exclude_nets,
                "virtual_anchors": virtual_anchors,
                "split_spans": split_spans,
                "exclude_gnd": True,
            }
            compiled = dsn_mod.compile_controlled_dsn(
                dsn_text,
                **{k: v for k, v in compile_kwargs.items() if k in compile_sig},
            )
            split_net_map = getattr(compiled, "split_net_map", None)
            virtual_pad_ids = tuple(getattr(compiled, "virtual_pad_ids", ()) or ())
            compiled_text = getattr(compiled, "dsn_text", None) or getattr(compiled, "text", "")
            if dsn_out:
                out_path = Path(dsn_out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(compiled_text, encoding="utf-8")
                compiled_dsn_path = out_path
            dsn_summary["compiled"] = True
            dsn_summary["excluded_nets"] = exclude_nets
            dsn_summary["locked_track_count"] = len(locked_tracks)
            dsn_summary["locked_via_count"] = len(locked_vias)
            if compiled_dsn_path is not None:
                dsn_summary["dsn_output_path"] = str(compiled_dsn_path)

        effective_ses_path = Path(ses_in) if ses_in else None
        if run_fr:
            target_dsn = compiled_dsn_path or (Path(dsn_in) if dsn_in else None)
            if target_dsn is None or not target_dsn.is_file():
                raise ToolArgumentError("run_freerouting requires dsn_input_path (or dsn_output_path).")
            target_ses = effective_ses_path or target_dsn.with_suffix(".ses")
            fr_res = dsn_mod.run_freerouting_cli(target_dsn, target_ses)
            dsn_summary["freerouting"] = (
                fr_res.to_compact_dict()
                if hasattr(fr_res, "to_compact_dict")
                else {
                    "ok": bool(getattr(fr_res, "ok", False)),
                    "ses_path": str(getattr(fr_res, "ses_path", target_ses)),
                    "error": getattr(fr_res, "error", None),
                }
            )
            if getattr(fr_res, "ok", False) and Path(target_ses).is_file():
                effective_ses_path = Path(target_ses)

        if effective_ses_path is not None and effective_ses_path.is_file():
            ses_text = effective_ses_path.read_text(encoding="utf-8", errors="replace")
            parse_sig = set(inspect.signature(dsn_mod.parse_ses_to_patches).parameters)
            parse_kwargs = {
                "split_net_map": split_net_map,
                "virtual_pad_ids": virtual_pad_ids,
                "lock": False,
            }
            ses_res = dsn_mod.parse_ses_to_patches(
                ses_text,
                **{k: v for k, v in parse_kwargs.items() if k in parse_sig},
            )
            ses_patches = []
            for p in getattr(ses_res, "patches", ()) or ():
                ses_patches.append(p.to_compact_dict() if hasattr(p, "to_compact_dict") else dict(p))
            patches.extend(ses_patches)
            dsn_summary["ses_imported"] = True
            dsn_summary["ses_patch_count"] = len(ses_patches)

        out["patches"] = patches
        out["dsn_orchestration"] = dsn_summary

    return plan, out


def _run_anchors(args):
    from eprjphys.mcp.server import _mint_or_reuse_board_handle, _mint_patch_handles
    from eprjphys.pipeline import load_board_cached

    board_path = args.get("board_path")
    if not board_path and (args.get("target_client_id") or args.get("target_document_uuid")):
        board_path = bound_board(args)
    if not board_path:
        raise ToolArgumentError("Provide board_path, board_ref, or a live panel target.")
    path = Path(board_path)
    board = load_board_cached(path)
    _, out = _plan_anchor_routes_with_optional_dsn(board, args)
    waive_esd = bool(args.get("waive_esd_unrouted", True))
    esd_mm, _ = _extract_esd_pin_pairs_payload(board)
    board_ref = _mint_or_reuse_board_handle(path, board_name=board.name or path.name)
    patch_refs = _mint_patch_handles(board_ref, out.get("patches", []))
    res = {
        "ok": True,
        "board_ref": board_ref,
        "patch_refs": patch_refs,
        "waive_esd_unrouted": waive_esd,
        **out,
    }
    res.pop("gateway_ops", None)
    if esd_mm:
        res["esd_pin_pairs_mm"] = esd_mm
    return res


def _infer_nets_from_patches(patch_dicts):
    nets = set()
    for p in patch_dicts or ():
        if not isinstance(p, dict):
            continue
        kind = str(p.get("kind") or "").strip().lower()
        params = p.get("params") if isinstance(p.get("params"), dict) else {}
        if kind == "route_anchor_span":
            for tr in p.get("tracks_mm") or params.get("tracks_mm") or p.get("tracks_mil") or ():
                if isinstance(tr, dict) and tr.get("net"):
                    nets.add(str(tr["net"]))
        elif kind == "meander_trace" and p.get("net"):
            nets.add(str(p["net"]))
    return sorted(nets)


def _run_orchestrate(server, args):
    from eprjphys.mcp.server import _HANDLE_STORE
    from eprjphys.pipeline import load_board_cached

    peer, _, _ = server.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    sync_rules = args.get("sync_rules", True)
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    waive_esd_unrouted = bool(args.get("waive_esd_unrouted", True))

    board_path = args.get("board_path")
    board = None
    patch_dicts = []
    diff_pairs = []
    equal_groups = []
    plan_dict = None
    extra_keepouts: list[tuple[float, float, float]] = []

    if args.get("patch_refs"):
        for ref in args["patch_refs"]:
            rec = _HANDLE_STORE.resolve(ref, expected_prefix="p")
            patch_dicts.append(rec.payload["patch"])
            if not board_path and rec.payload.get("board_path"):
                board_path = rec.payload["board_path"]
        if board_path and Path(board_path).is_file():
            board = load_board_cached(Path(board_path))
        nets_in_patches = _infer_nets_from_patches(patch_dicts)
        if args.get("pair") and len(nets_in_patches) == 2:
            diff_pairs = [
                {
                    "name": str(args["pair"]),
                    "positive_net": nets_in_patches[0],
                    "negative_net": nets_in_patches[1],
                }
            ]
        if len(nets_in_patches) >= 2:
            equal_groups = [
                {
                    "name": str(args.get("pair") or "EPRJPHYS_ORCH"),
                    "nets": nets_in_patches,
                }
            ]
    else:
        if not board_path:
            board_path = bound_board(args)
        board = load_board_cached(Path(board_path))
        plan, plan_dict = _plan_anchor_routes_with_optional_dsn(board, args)
        diff_pairs = list(getattr(plan, "diff_pairs", ()) or ())
        equal_groups = list(getattr(plan, "equal_groups", ()) or ())
        patch_dicts = list(plan_dict.get("patches", []))
        if getattr(plan, "status", None) == "blocked" and not patch_dicts:
            return {
                "ok": False,
                "status": "blocked",
                "error": getattr(plan, "blocked_reason", None) or "Anchor-span routing blocked.",
                "plan": plan_dict,
            }

    esd_pin_pairs_mm, esd_pin_pairs_mil = (
        _extract_esd_pin_pairs_payload(board)
        if (board is not None and waive_esd_unrouted)
        else ([], [])
    )

    reply = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        native_patches = [_anchor_span_patch_to_native_mil(p) for p in patch_dicts]
        ask_args = {
            **{k: v for k, v in args.items() if k != "gateway_ops"},
            "patches": native_patches,
            "sync_rules": bool(sync_rules) if attempt == 0 else False,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mm": esd_pin_pairs_mm,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        reply = server.panel_mailbox.ask(peer, "orchestrate", ask_args)
        if not reply.get("ok"):
            break
        if (
            reply.get("rolledBack")
            and reply.get("newErrorSamples")
            and attempt < max_retries
            and board_path
        ):
            new_keepouts = _extract_conflict_keepouts_mm(reply.get("newErrorSamples"))
            if new_keepouts:
                extra_keepouts.extend(new_keepouts)
                board = load_board_cached(Path(board_path))
                retry_args = dict(args)
                retry_args.pop("patch_refs", None)
                if not retry_args.get("pair") and not retry_args.get("nets") and patch_dicts:
                    retry_nets = _infer_nets_from_patches(patch_dicts)
                    if retry_nets:
                        retry_args["nets"] = retry_nets
                plan, plan_dict = _plan_anchor_routes_with_optional_dsn(
                    board,
                    retry_args,
                    extra_keepouts_mm=extra_keepouts,
                )
                if plan_dict.get("patches"):
                    patch_dicts = list(plan_dict.get("patches", []))
                    continue
        break

    reply = reply or {"ok": False, "error": "No reply from panel."}
    ok = bool(reply.get("committed")) if patch_dicts else bool(reply.get("ok"))
    result = {
        **reply,
        "ok": ok,
        "attempts": attempts,
        "extra_keepouts_mm": [list(k) for k in extra_keepouts],
    }
    result.pop("gateway_ops", None)
    if plan_dict is not None:
        result["plan"] = plan_dict
    return result


def execute(name, args):
    action = ACTIONS[name]
    if action == "meander":
        if not args.get("board_path") and (
            args.get("target_client_id") or args.get("target_document_uuid")
        ) and current_bridge() is None:
            return _via_engine(name, args)
        return _run_meander(args)
    if action == "anchors":
        if not args.get("board_path") and (
            args.get("target_client_id") or args.get("target_document_uuid")
        ) and current_bridge() is None:
            return _via_engine(name, args)
        return _run_anchors(args)
    if action == "savepoint":
        from eprjphys.vcs.savepoint import savepoint

        return savepoint(args)
    if name.startswith("eprjphys_gate_") and not args.get("job_id"):
        if not args.get("repo_root"):
            raise ToolArgumentError("Specify repo_root or job_id.")
        return {"ok": True, **read_gate(action, args)}
    if action == "thresholds" and args.get("repo_root"):
        from eprjphys.vcs.manifest import default_manifest, load_manifest, validate_manifest

        if any(k in args for k in LIVE):
            raise ToolArgumentError("Choose a saved repository or a live panel, not both.")
        root = Path(args["repo_root"]).resolve(strict=True)
        path = next(
            (root / n for n in ("eprjphys.yaml", "eprjphys.yml") if (root / n).is_file()), None
        )
        manifest = load_manifest(path) if path else default_manifest()
        return {
            "ok": True,
            "source": str(path) if path else "defaults",
            "manifest": manifest.to_dict(),
            "validation_errors": validate_manifest(manifest),
        }
    server = current_bridge()
    if server is None:
        # A board_ref belongs to its issuing process. A standalone stdio server
        # forwarding discovery to the engine needs its own handle for follow-up calls.
        result = _via_engine(name, args)
        if result.get("ok") and result.get("board_ref") and result.get("board_path"):
            from eprjphys.mcp.server import _mint_or_reuse_board_handle

            path = Path(result["board_path"])
            result["board_ref"] = _mint_or_reuse_board_handle(path, board_name=path.name)
        return result
    if args.get("job_id"):
        return _job(server, action, args)
    if action == "mirror":
        if args.get("gateway_export"):
            return _gateway_export(server, args)
        if args.get("document_uuid"):
            raise ToolArgumentError("For a live panel, specify target_document_uuid.")
    if action == "peers":
        return {
            "ok": True,
            "peers": server.panel_mailbox.peers(server.lease_manager),
            "cached_boards": [_identity(e) for e in server.board_cache.workbench_entries()],
        }
    if action in {"directory", "activity"}:
        entry = _cached(server, args)
        if action == "activity":
            with entry._rail_cache_lock:
                history = list(reversed(entry.analysis_history))
            return {"ok": True, **_identity(entry), "scope": "cached_board", **page(history, args)}
        return {"ok": True, **_directory(entry)}
    if action == "equalize":
        return _run_equalize(server, args)
    if action == "orchestrate":
        return _run_orchestrate(server, args)
    peer, _, _ = server.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    reply = server.panel_mailbox.ask(peer, action, args)
    if action == "mirror" and reply.get("ok"):
        if not reply.get("board_token"):
            raise ValueError("Panel returned no synchronized board.")
        return {"ok": True, **_directory(_cached(server, reply))}
    return reply
