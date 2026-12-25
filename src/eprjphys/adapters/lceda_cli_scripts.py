"""Editor JS patch builders, stub verification and PCB document identity for `lceda-pro`."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.adapters.lceda_cli_env import _layer_id_from_name, _mm_to_mil
from eprjphys.adapters.lceda_cli_types import FileSnapshot, LcedaValidationError
from eprjphys.adapters.native_lines import LINE_SCRIPT, native_args
from eprjphys.patching.line_edits import is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind

_CREATE_VIA = """
async function createVia(p) {
  const ids = [];
  for (const [sx,sy,ex,ey] of p.segments) {
    const line = await eda.pcb_PrimitiveLine.create(
        p.net,p.layerId,sx,sy,ex,ey,p.widthMil,false);
    if (!line) throw new Error("Stub creation failed");
    const lineId = line.getState_PrimitiveId();
    if (!lineId || (typeof eda.pcb_PrimitiveLine.get === "function" &&
                    !await eda.pcb_PrimitiveLine.get(lineId))) {
      throw new Error("Stub readback failed");
    }
    ids.push(lineId);
  }
  const via = await eda.pcb_PrimitiveVia.create(
      p.net,p.x,p.y,p.holeDiameter,p.diameter,p.viaType,null,null,false);
  if (!via) throw new Error("Via creation failed");
  ids.push(via.getState_PrimitiveId());
  return {applied:true, kind:p.kind, primitiveId:ids[ids.length-1], primitiveIds:ids};
}
"""

_FIT_MLCC_SCRIPT = """
const a = __CLI__.args, api = eda.pcb_PrimitiveComponent;
const old = await api.get(a.id);
if (!old || old.getState_Designator() !== a.ref || old.getState_PrimitiveLock()) {
    throw new Error('Missing, ambiguous or locked BOM site');
}
const fields = { ...(old.getState_OtherProperty() || {}) };
for (const k of Object.keys(fields)) {
    const key = k.toLowerCase().replace(/[ _]/g, '');
    if (['supplierpart','supplierpartnumber','lcscpart','lcscpartnumber','description',
         'lcscpartname','productname','manufacturerpartnumber','voltage','temperaturecoefficient',
         '描述','立创编号','商品编号','商品名称','型号','耐压'].includes(key)) fields[k] = '';
}
Object.assign(fields, {Value:a.value, MPN:a.mpn, 'Manufacturer Part':a.mpn,
    'Rated Voltage':a.rating, Dielectric:a.dielectric, DNP:'false'});
const {groupId} = await eda.pcb_Document.beginCommandGroup(a.label);
try {
    await api.modify(a.id, {addIntoBom:true, name:a.value, manufacturer:a.maker,
        manufacturerId:a.mpn, supplier:null, supplierId:null, otherProperty:fields});
    const now = await api.get(a.id);
    if (!now || now.getState_Designator() !== a.ref || !now.getState_AddIntoBom() ||
        now.getState_ManufacturerId() !== a.mpn || now.getState_Manufacturer() !== a.maker ||
        now.getState_SupplierId() || now.getState_OtherProperty()?.Value !== a.value) {
        throw new Error('Incomplete BOM readback');
    }
    await eda.pcb_Document.commitCommandGroup(groupId);
    return {applied:true, kind:'fit_mlcc', primitiveId:a.id};
} catch (err) {
    await eda.pcb_Document.rollbackCommandGroup(groupId);
    throw err;
}
"""

_WIDEN_BY_ID_SCRIPT = (
    "const { groupId } = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);"
    "\ntry {\n"
    "  await eda.pcb_PrimitiveLine.modify(__CLI__.args.primitiveId, "
    "{ lineWidth: __CLI__.args.lineWidthMil });\n"
    "  await eda.pcb_Document.commitCommandGroup(groupId);\n"
    "  return { applied: true, kind: 'widen_trace', "
    "primitiveId: __CLI__.args.primitiveId };\n"
    "} catch (err) {\n"
    "  await eda.pcb_Document.rollbackCommandGroup(groupId);\n"
    "  throw err;\n"
    "}"
)

_WIDEN_BY_COORDS_SCRIPT = (
    "const { groupId } = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);\n"
    "try {\n"
    "  const allLines = await eda.pcb_PrimitiveLine.getAll(__CLI__.args.net, "
    "__CLI__.args.layerId);\n"
    "  const tol = 2.0;\n"
    "  let target = null;\n"
    "  for (const ln of (allLines || [])) {\n"
    "    const sx = ln.getState_StartX(), sy = ln.getState_StartY();\n"
    "    const ex = ln.getState_EndX(), ey = ln.getState_EndY();\n"
    "    const fwd = Math.hypot(sx - __CLI__.args.sx, sy - __CLI__.args.sy) < tol && "
    "Math.hypot(ex - __CLI__.args.ex, ey - __CLI__.args.ey) < tol;\n"
    "    const rev = Math.hypot(sx - __CLI__.args.ex, sy - __CLI__.args.ey) < tol && "
    "Math.hypot(ex - __CLI__.args.sx, ey - __CLI__.args.sy) < tol;\n"
    "    if (fwd || rev) { target = ln.getState_PrimitiveId(); break; }\n"
    "  }\n"
    "  if (!target) throw new Error('Matching trace primitive not found');\n"
    "  await eda.pcb_PrimitiveLine.modify(target, "
    "{ lineWidth: __CLI__.args.lineWidthMil });\n"
    "  await eda.pcb_Document.commitCommandGroup(groupId);\n"
    "  return { applied: true, kind: 'widen_trace', primitiveId: target };\n"
    "} catch (err) {\n"
    "  await eda.pcb_Document.rollbackCommandGroup(groupId);\n"
    "  throw err;\n"
    "}"
)

_SINGLE_VIA_SCRIPT = (
    _CREATE_VIA
    + """
const started = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);
const groupId = started && typeof started === 'object' ? started.groupId : started;
if (groupId == null || groupId === false || groupId === '') throw new Error("No command group");
try {
  const result = await createVia(__CLI__.args);
  const committed = await eda.pcb_Document.commitCommandGroup(groupId);
  if (committed === false) throw new Error("Commit failed");
  return result;
} catch(err) {
  await eda.pcb_Document.rollbackCommandGroup(groupId);
  throw err;
}
"""
)

_THERMAL_RULE_RE = re.compile(r"thermal|spoke|热焊|连接筋", re.I)


def _culprit(issue: Any, patches: Sequence[AdditivePatch]) -> str | None:
    if issue.x_mm is None or issue.y_mm is None:
        return None
    pos = (issue.x_mm, issue.y_mm)
    thermal = _THERMAL_RULE_RE.search(issue.rule + " " + issue.message)
    candidates: list[tuple[float, str]] = []
    for patch in patches:
        p = patch.params
        dist = math.dist(pos, (p["x_mm"], p["y_mm"]))
        radius = 2.5 if thermal else p["pad_mm"] / 2 + 0.5
        if dist <= radius:
            candidates.append((dist, patch.patch_id))
        points = p.get("stub_points_mm", [])
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = b[0] - a[0], b[1] - a[1]
            denom = dx * dx + dy * dy
            if denom <= 1.0e-12:
                continue
            t = min(1.0, max(0.0, ((pos[0] - a[0]) * dx + (pos[1] - a[1]) * dy) / denom))
            d = math.dist(pos, (a[0] + t * dx, a[1] + t * dy))
            if d <= p["stub_width_mm"] / 2 + 0.5:
                candidates.append((d, patch.patch_id))
    return min(candidates)[1] if candidates else None


def _build_patch_invoke_script(
    patch: AdditivePatch,
    layer_id_to_name: Mapping[int, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a command-group-wrapped JS snippet for a real `AdditivePatch`."""
    if is_line_plan(patch):
        layer_id = _layer_id_from_name(
            patch.layer, layer_id_to_name or {1: "TopLayer", 2: "BottomLayer"}
        )
        if layer_id not in (1, 2) and layer_id not in (layer_id_to_name or {}):
            raise ValueError("Unknown LINE layer")
        return LINE_SCRIPT, native_args(patch, layer_id)

    if patch.kind == PatchKind.FIT_MLCC:
        # Only populate or replace a bound footprint. No part search or remote lookup.
        p = patch.params
        if not p.get("component_id") or not p.get("refdes") or not p.get("mpn"):
            raise ValueError("A native BOM edit needs a unique device ID and MPN.")
        return _FIT_MLCC_SCRIPT, {
            "label": f"eprjphys:{patch.patch_id}",
            "id": p["component_id"],
            "ref": p["refdes"],
            "maker": p["manufacturer"],
            "mpn": p["mpn"],
            "value": p["value"],
            "rating": f"{p['rated_v']}V",
            "dielectric": p["dielectric"],
        }

    if patch.kind == PatchKind.WIDEN_TRACE:
        line_id = str(patch.params.get("primitive_id") or "")
        target_w_mm = float(patch.params["target_width_mm"])
        target_w_mil = round(_mm_to_mil(target_w_mm), 3)
        if line_id:
            return _WIDEN_BY_ID_SCRIPT, {
                "label": f"eprjphys:{patch.patch_id}",
                "primitiveId": line_id,
                "lineWidthMil": target_w_mil,
            }

        start = patch.params.get("start_mm", (0.0, 0.0))
        end = patch.params.get("end_mm", (0.0, 0.0))
        layer_id = _layer_id_from_name(patch.layer, layer_id_to_name)
        return _WIDEN_BY_COORDS_SCRIPT, {
            "label": f"eprjphys:{patch.patch_id}",
            "net": patch.net,
            "layerId": layer_id,
            "sx": round(_mm_to_mil(float(start[0])), 3),
            "sy": round(_mm_to_mil(float(start[1])), 3),
            "ex": round(_mm_to_mil(float(end[0])), 3),
            "ey": round(_mm_to_mil(float(end[1])), 3),
            "lineWidthMil": target_w_mil,
        }

    # All via-adding patch kinds (ADD_THERMAL_VIA, ADD_CURRENT_VIA, ADD_STITCHING_VIA, ADD_PAD_VIA)
    x_mil = round(_mm_to_mil(float(patch.params["x_mm"])), 3)
    y_mil = round(_mm_to_mil(float(patch.params["y_mm"])), 3)
    hole_mil = round(_mm_to_mil(float(patch.params.get("drill_mm", 0.3))), 3)
    pad_mil = round(_mm_to_mil(float(patch.params.get("pad_mm", 0.6))), 3)
    # EPCB_PrimitiveViaType: VIA=0, BLIND=1, SUTURE=2
    via_type = 2 if patch.kind == PatchKind.ADD_STITCHING_VIA else 0
    extra: dict[str, Any] = {"segments": []}
    if patch.kind == PatchKind.ADD_PAD_VIA:
        p = patch.params
        layer = _layer_id_from_name(
            p["stub_layer"], layer_id_to_name or {1: "TopLayer", 2: "BottomLayer"}
        )
        points = p["stub_points_mm"]
        width = float(p["stub_width_mm"])
        if (
            len(points) not in (2, 3)
            or not 0.2 <= width <= 0.4
            or layer not in (1, 2)
            or math.dist(points[-1], (p["x_mm"], p["y_mm"])) > 1e-5
        ):
            raise ValueError("Invalid fanout geometry")
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            if max(dx, dy) < 1e-6 or min(dx, dy, abs(dx - dy)) > 1e-5:
                raise ValueError("Invalid fanout angle")
            extra["segments"].append([round(_mm_to_mil(t), 3) for t in (*a, *b)])
        extra.update(layerId=layer, widthMil=round(_mm_to_mil(width), 3))

    return _SINGLE_VIA_SCRIPT, {
        **extra,
        "label": f"eprjphys:{patch.patch_id}",
        "kind": patch.kind.value,
        "net": patch.net,
        "x": x_mil,
        "y": y_mil,
        "holeDiameter": hole_mil,
        "diameter": pad_mil,
        "viaType": via_type,
    }


def _saved_stub_is_connected(board: Any, patch: AdditivePatch) -> bool:
    """Require the full trace footprint, even if LC EDA merged overlapping lines."""
    from shapely import LineString, union_all

    params = patch.params
    requested = LineString(params["stub_points_mm"]).buffer(params["stub_width_mm"] / 2)
    # The editor may coalesce a fanout into a wider existing trace, or split a
    # segment at the via centre. Only same-layer, same-net lines count here.
    candidates = []
    x0, y0, x1, y1 = requested.bounds
    for trace in board.traces:
        if trace.net != patch.net or trace.layer != params["stub_layer"]:
            continue
        r = trace.width_mm / 2 + 0.005
        (ax, ay), (bx, by) = trace.start_mm, trace.end_mm
        if (
            min(ax, bx) > x1 + r
            or max(ax, bx) < x0 - r
            or min(ay, by) > y1 + r
            or max(ay, by) < y0 - r
        ):
            continue
        candidates.append(LineString([trace.start_mm, trace.end_mm]).buffer(r))
    return bool(candidates and union_all(candidates).covers(requested))


def _pcb_uuid(snapshot: FileSnapshot) -> str | None:
    uuid = None
    if snapshot.path.suffix.lower() == ".epcb2":
        from eprjphys.adapters.jlc_records import decode_payload

        # An exported .epcb2 can start with many library SYMBOL and FOOTPRINT
        # documents. Only the PCB header identifies the board to be edited.
        for line_no, line in enumerate(snapshot.content.splitlines(), 1):
            if line_no == 1 and line.startswith(b"\xef\xbb\xbf"):
                line = line[3:]
            header, sep, body = line.partition(b"||")
            if sep and b'"DOCHEAD"' in header:
                try:
                    _, document = decode_payload(
                        body, place=f"{snapshot.path.name} line {line_no} (DOCHEAD)"
                    )
                except (ValueError, UnicodeDecodeError) as exc:
                    raise LcedaValidationError(
                        f"Unreadable DOCHEAD in {snapshot.path.name} line {line_no}: "
                        f"{describe_error(exc)}"
                    ) from exc
                if not isinstance(document, dict) or document.get("docType") != "PCB":
                    continue
                if uuid is not None or not document.get("uuid"):
                    raise LcedaValidationError("Ambiguous PCB document identity")
                uuid = document["uuid"]
        if not uuid:
            raise LcedaValidationError("Missing PCB document identity")
    return uuid


__all__ = [
    "_CREATE_VIA",
    "_build_patch_invoke_script",
    "_culprit",
    "_pcb_uuid",
    "_saved_stub_is_connected",
]
