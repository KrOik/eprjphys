"""Select a single write channel for one immutable anchor routing preview."""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.units import MIL_TO_MM


def snapshot_digest(path: Path) -> str | None:
    """Bind archive bytes or every source contributing to a project directory."""
    if path.is_dir() or path.suffix.lower() in (".eprj3", ".kicad_pcb", ".kicad_pro"):
        from eprjphys.orchestration.project_cache import read_project

        return read_project(path).stamp.hex()
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def route_source(path: Path, pcb_index: int | None = None):
    """Use the selected PCB for initial planning, execution and rollback retries."""
    from eprjphys.orchestration.project_cache import read_project

    project = read_project(path, pcb_index)
    project.require_single()
    doc = project.documents[(pcb_index or 1) - 1] if project.documents else None
    return project.board, doc.document_uuid if doc else None


def routing_args(args: Mapping[str, Any]) -> dict[str, Any]:
    """Choose representable defaults before planning. Never alter explicit constraints."""
    data = {k: v for k, v in args.items() if v is not None}
    writer = data.pop("writer", "panel")
    if writer == "panel":
        return data
    if writer != "gateway":
        raise ValueError("Unknown route writer")
    if any(
        data.get(k)
        for k in (
            "dsn_input_path",
            "dsn_output_path",
            "ses_input_path",
            "run_freerouting",
            "include_esd_crystal_fixes",
        )
    ):
        raise ValueError("Gateway cannot combine routing with DSN, SES or auxiliary edits.")
    data.setdefault("style", "45deg")
    data.setdefault("relocate_gnd_vias", False)
    anchors = data.get("anchors", ())
    if not data.get("spans") and len(anchors) >= 2:
        data["spans"] = [
            dict(
                span_id="span_1",
                start_endpoint=anchors[0]["node_id"],
                end_endpoint=anchors[-1]["node_id"],
                via_anchors=[a["node_id"] for a in anchors[1:-1]],
                pair=data.get("pair"),
                nets=data.get("nets") or [],
            )
        ]
    data["spans"] = [
        {**span, "constraints": {"lock": False, **(span.get("constraints") or {})}}
        for span in data.get("spans", ())
    ]
    return data


def layer_name_to_id(layer: Any) -> int | None:
    if layer is None:
        return None
    if isinstance(layer, (int, float)) and not isinstance(layer, bool):
        return int(layer)
    low = re.sub(r"\s+", "", str(layer).lower())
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
    match = re.search(r"inner(?:_?layer)?_?(\d+)", low)
    if match:
        return 14 + int(match.group(1))
    return None


def _mil(value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError("Missing or invalid route dimension.")
    return round(value / MIL_TO_MM, 6)


def gateway_actions(patches: list[dict], document: str | None = None) -> list[dict]:
    """Compile the complete additive subset. Never approximate, split out, or drop edits."""
    tracks: list[dict] = []
    vias: list[dict] = []
    for patch in patches:
        params = patch.get("params") or {}
        if patch.get("kind") != "route_anchor_span":
            raise ValueError(f"Gateway cannot execute {patch.get('kind')} in a route batch.")
        if params.get("lock", True) or patch.get("lock"):
            raise ValueError("Gateway cannot lock a route.")
        if any(
            src.get(k)
            for src in (patch, params)
            for k in (
                "replace_existing_span",
                "old_segments_mm",
                "old_segments_mil",
                "tracks_mil",
                "vias_mil",
            )
        ):
            raise ValueError("Gateway only accepts new copper from a validated mm plan.")
        if not params.get("tracks_mm"):
            raise ValueError("Missing route geometry.")
        nets = set()
        for track in params["tracks_mm"]:
            layer = layer_name_to_id(track.get("layer"))
            net = track.get("net")
            width = _mil(track.get("width_mm"))
            if layer not in (1, 2) or not net or width <= 0:
                raise ValueError("Gateway needs a named outer-layer track with a positive width.")
            if track.get("arcs_mm") or track.get("arcs_mil") or not track.get("lines_mm"):
                raise ValueError("Gateway cannot preserve arcs or empty tracks.")
            nets.add(net)
            for segment in track["lines_mm"]:
                if len(segment) != 4:
                    raise ValueError("Unsupported segment.")
                x, y, x2, y2 = map(_mil, segment)
                if (x, y) == (x2, y2):
                    raise ValueError("Degenerate route segment.")
                if tracks and (
                    tracks[-1]["net"],
                    tracks[-1]["layer"],
                    tracks[-1]["width"],
                    tracks[-1]["points"][-1],
                ) == (net, layer, width, [x, y]):
                    tracks[-1]["points"].append([x2, y2])
                else:
                    tracks.append(
                        dict(net=net, layer=layer, width=width, points=[[x, y], [x2, y2]])
                    )
        pair = params.get("diff_pair")
        if pair and nets != {pair.get("pos_net"), pair.get("neg_net")}:
            raise ValueError("Incomplete differential pair.")
        for via in params.get("vias_mm", ()):
            layers = {layer_name_to_id(via.get(k)) for k in ("start_layer", "end_layer")}
            diameter, hole = _mil(via.get("pad_mm")), _mil(via.get("drill_mm"))
            if layers != {1, 2} or via.get("net") not in nets or not 0 < hole < diameter:
                raise ValueError("Gateway supports only through vias on the planned nets.")
            vias.append(
                dict(
                    net=via["net"],
                    x=_mil(via.get("x_mm")),
                    y=_mil(via.get("y_mm")),
                    diameter=diameter,
                    holeDiameter=hole,
                )
            )
    target = {"pcbUuid": document} if document else {}
    actions = [{"action": "route_tracks", "tracks": tracks, **target}]
    if vias:
        actions.append({"action": "add_vias", "vias": vias, **target})
    return actions


def execution_receipt(
    out: dict, args: Mapping[str, Any], board_ref: str, digest: str | None
) -> dict:
    """Identify a preview's source even if there is no executable change."""
    writer = args.get("writer", "panel")
    reserved = set(args.get("nets") or ())
    reserved.update(out.get("target_nets") or ())
    for span in (*(args.get("spans") or ()), *(out.get("spans") or ())):
        reserved.update(span.get("nets") or ())
    for patch in out.get("patches") or ():
        params = patch.get("params") or {}
        for copper in (*params.get("tracks_mm", ()), *params.get("vias_mm", ())):
            if copper.get("net"):
                reserved.add(copper["net"])
    return {
        "writer": writer,
        "state": "blocked",
        "committed": False,
        "board_ref": board_ref,
        "target_document_uuid": args.get("target_document_uuid"),
        "source_fingerprint": digest,
        "automatic_fallback": False,
        "reserved_nets": sorted(reserved),
    }


def prepare_execution(
    out: dict, args: Mapping[str, Any], board_ref: str, digest: str | None
) -> list[dict]:
    """Return only panel candidates for handle minting. Gateway never receives handles."""
    execution = out["execution"] = execution_receipt(out, args, board_ref, digest)
    writer = execution["writer"]
    patches = out.pop("patches", []) or []
    if out.get("status") != "planned" or not out.get("rule_check_passed", False) or not patches:
        # A geometric path may exist while the physical rule check rejects it.
        # The public result describes what the selected writer can actually use.
        if out.get("status") == "planned":
            out["topology_status"] = "planned"
            out["status"] = "blocked"
        if not out.get("blocked_reason"):
            finding = next(
                (f for f in out.get("rule_check_findings") or () if f.get("blocking")), {}
            )
            out["blocked_reason"] = finding.get("rule_id") or (
                "Route rule check failed." if not out.get("rule_check_passed")
                else "No complete executable route."
            )
        out["rule_check_passed"] = False
        execution["reason"] = out["blocked_reason"]
        return []
    execution["batch_id"] = uuid.uuid4().hex
    if writer == "gateway":
        try:
            actions = gateway_actions(patches, args.get("target_document_uuid"))
        except ValueError as exc:
            out.pop("meander_plan", None)
            out.update(status="blocked", blocked_reason=str(exc), rule_check_passed=False)
            execution["reason"] = "unsupported_gateway_operation"
            return []
        execution.update(
            state="ready_for_gateway",
            tool="eda_pcb",
            actions=actions,
            units="mil",
            atomic=False,
            sync_rules=False,
            preflight=["confirm_active_pcb", "confirm_unchanged_source", "verify_rules"],
            postflight=["refresh_board", "native_drc", "check_impedance_and_path_skew"],
            on_uncertain_write="stop_and_read_back",
        )
        return []
    execution.update(state="ready_for_panel", tool="eprjphys_workbench_apply_route")
    for index, patch in enumerate(patches):
        patch["_route_batch"] = {
            "id": execution["batch_id"],
            "index": index,
            "count": len(patches),
            "board_ref": board_ref,
            "digest": digest,
            "document": args.get("target_document_uuid"),
            "client": args.get("target_client_id"),
        }
    # Replanning after a confirmed rollback must preserve the preview's original constraints.
    patches[0]["_route_batch"]["request"] = routing_args(args)
    # The empty list is significant: no equalization was requested for this batch.
    patches[0]["_route_batch"]["equal_groups"] = out.get("equal_groups") or []
    return patches


def panel_batch_error(patches: list[dict], args: Mapping[str, Any], path: str | None) -> str | None:
    tags = [p.get("_route_batch") or {} for p in patches]
    if not any(tags):  # Legacy handles.
        return None
    first = tags[0]
    if first.get("count") != len(tags) or any(
        tag.get("id") != first.get("id") or tag.get("index") != index
        for index, tag in enumerate(tags)
    ):
        return "Supply the complete ordered patch_refs from one panel preview."
    if args.get("board_ref") and first.get("board_ref") != args["board_ref"]:
        return "Route preview belongs to another board."
    for key, selector in (("document", "target_document_uuid"), ("client", "target_client_id")):
        expected = first.get(key)
        actual = args.get(selector)
        if (expected or actual) and expected != actual:
            return "Use the panel and document selected when planning. Synchronize and replan."
    digest = first.get("digest")
    if not digest or not path or digest != snapshot_digest(Path(path)):
        return "Board snapshot is missing or changed. Synchronize and replan."
    return None
