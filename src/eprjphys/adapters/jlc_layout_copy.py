"""Create a verified, additive JLC Pro archive copy without opening an editor."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from collections import Counter, defaultdict
from copy import copy
from pathlib import Path

import shapely as sh

from eprjphys.core.net_classification import is_unassigned_net_name, paired_routing_nets
from eprjphys.core.units import MIL_TO_MM

from .jlc_eprj3 import _check_zip_archive_metadata, _open_archive
from .jlc_footprints import _FootprintPlacement
from .jlc_format_audit import audit_jlc_project_format
from .jlc_records import RecordReader, decode_payload
from .pcb_documents import load_document, pcb_documents

_KINDS = ("moves", "lines", "vias", "fills")


def _fields(row, name, required, optional=()):
    if (
        not isinstance(row, dict)
        or not required <= row.keys()
        or row.keys() - required - set(optional)
    ):
        raise ValueError(
            f"Invalid {name} fields. Required {sorted(required)}, optional {list(optional)}."
        )


def _items(rows, name, limit=10000):
    if not isinstance(rows, list) or len(rows) > limit:
        raise ValueError(f"{name} must be an array of at most {limit} items.")
    return rows


def _number(value, name, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{name} must be a finite number in [{low}, {high}].")
    return float(value)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _mm(value):
    return _number(value, "coordinate (mm)", -1e5, 1e5)


def _mil(mm):
    return round(mm / MIL_TO_MM, 9)


def _points(row):
    result = []
    for p in _items(row["points_mm"], "points_mm", 10000):
        if not isinstance(p, list) or len(p) != 2:
            raise ValueError("points_mm requires [x, y] pairs.")
        point = (_mm(p[0]), _mm(p[1]))
        if result and math.dist(result[-1], point) < 1e-6:
            raise ValueError("Zero length edge.")
        result.append(point)
    if len(result) < 2:
        raise ValueError("Expected at least two points.")
    return result


def _copper(board, plan):
    """Compile explicit primitives only. FILL does not create a rule-driven pour."""
    layers = board.copper_layers()
    names = {layer.name: layer.layer_id for layer in layers}
    if len(names) != len(layers):
        raise ValueError("Ambiguous copper layer names.")
    result = []
    point_count = 0
    keys = {
        "lines": {"net", "layer", "width_mm", "points_mm"},
        "vias": {"net", "x_mm", "y_mm", "diameter_mm", "hole_mm"},
        "fills": {"net", "layer", "points_mm"},
    }
    reserved = paired_routing_nets(board) if any(plan.get(k) for k in keys) else ()
    for kind in keys:
        for row in plan.get(kind, []):
            _fields(row, kind, keys[kind])
            net = row["net"]
            if not isinstance(net, str) or net not in board.nets or is_unassigned_net_name(net):
                raise ValueError(f"Unknown or unassigned net {net!r}.")
            if net in reserved:
                raise ValueError(
                    f"Paired signal {net!r} requires patch plan-route and, for existing routes, "
                    "patch plan-length-match. Do not write either leg through layout-copy."
                )
            if kind == "vias":
                diameter = _number(row["diameter_mm"], "diameter_mm", 0.001, 100)
                hole = _number(row["hole_mm"], "hole_mm", 0.001, 100)
                if _mil(diameter) <= _mil(hole) or len(names) < 2:
                    raise ValueError("Through via needs two copper layers and a positive annulus.")
                result.append(
                    (
                        "VIA",
                        dict(
                            netName=net,
                            centerX=_mil(_mm(row["x_mm"])),
                            centerY=_mil(_mm(row["y_mm"])),
                            viaType="NORMAL",
                            viaDiameter=_mil(diameter),
                            holeDiameter=_mil(hole),
                            topSolderExpansion=-1000,
                            bottomSolderExpansion=-1000,
                        ),
                    )
                )
                continue
            layer = row["layer"]
            if not isinstance(layer, str) or names.get(layer) is None:
                raise ValueError(f"Unknown copper layer {layer!r}.")
            common = dict(netName=net, layerId=names[layer])
            pts = _points(row)
            point_count += len(pts)
            if point_count > 100000:
                raise ValueError("Too many copper points.")
            if kind == "lines":
                width = _mil(_number(row["width_mm"], "width_mm", 0.0001, 100))
                for a, b in zip(pts, pts[1:], strict=False):
                    result.append(
                        (
                            "LINE",
                            dict(
                                **common,
                                startX=_mil(a[0]),
                                startY=_mil(a[1]),
                                endX=_mil(b[0]),
                                endY=_mil(b[1]),
                                width=width,
                            ),
                        )
                    )
            else:
                if pts[-1] == pts[0]:
                    pts.pop()
                if len(set(pts)) < 3 or not sh.Polygon(pts).is_valid:
                    raise ValueError("FILL requires a single simple polygon.")
                path = [
                    _mil(pts[0][0]),
                    _mil(pts[0][1]),
                    "L",
                    *(_mil(v) for point in pts[1:] + pts[:1] for v in point),
                ]
                result.append(
                    (
                        "FILL",
                        dict(
                            **common,
                            width=0.2,
                            fillStyle="SOLID",
                            path=[path],
                            isBridgingCopper=False,
                            networkList=[],
                            refs=[],
                        ),
                    )
                )
    return result


def _saved_copper(board):
    """Screen actual pad outlines against frozen metal, including off-center track contacts."""
    # Query exact centerline distance instead of tessellating thousands of round caps.
    groups = defaultdict(list)
    for line in board.traces:
        groups[line.layer, line.width_mm / 2].append(sh.LineString([line.start_mm, line.end_mm]))
    for poly in board.polygons:
        groups[poly.layer, 0].append(sh.Polygon(poly.exterior_mm, poly.holes_mm))
    for via in board.vias:
        if not via.is_tht_pad:
            groups["Multi-Layer", via.pad_mm / 2].append(sh.Point(via.x_mm, via.y_mm))
    return {key: sh.STRtree(shapes) for key, shapes in groups.items()}


def _moves(board, plan):
    result = {}
    if not plan.get("moves"):
        return result
    parts = defaultdict(list)
    pads = defaultdict(list)
    for c in board.components:
        parts[c.refdes].append(c)
    for pad in board.pads:
        pads[pad.refdes].append(pad)
    copper = _saved_copper(board)
    for row in plan["moves"]:
        _fields(row, "move", {"ref", "x_mm", "y_mm", "angle_deg"})
        ref = row["ref"]
        if not isinstance(ref, str) or not ref.strip() or len(parts[ref]) != 1:
            raise ValueError(f"Unknown or ambiguous component {ref!r}.")
        part = parts[ref][0]
        if part.component_id in result:
            raise ValueError(f"Repeated move for {ref}.")
        angle = _number(row["angle_deg"], "angle_deg", -360, 360)
        motion = _FootprintPlacement(
            (_mm(row["x_mm"]), _mm(row["y_mm"])),
            (part.x_mm, part.y_mm),
            (angle - part.angle_deg) % 360,
        )
        if motion.anchor_mm == motion.origin_mm and not motion.angle:
            raise ValueError(f"Empty move for {ref}.")
        if not pads[ref] or any(p.is_placeholder or not p.copper_polygons for p in pads[ref]):
            raise ValueError(f"Missing physical pads for {ref}.")
        for pad in pads[ref]:
            for poly in pad.copper_polygons:
                shape = sh.Polygon(poly.exterior_mm, poly.holes_mm)
                for (layer, radius), tree in copper.items():
                    if (
                        layer != pad.layer
                        and "Multi-Layer" not in (layer, pad.layer)
                        and not pad.drill_mm
                    ):
                        continue
                    if tree.query(shape, predicate="dwithin", distance=radius + 1e-8).size:
                        raise ValueError(
                            f"{ref} touches saved copper. Moving routed parts is unsupported."
                        )
        result[part.component_id] = motion
    return result


def _transform(body, motion):
    if any(body.get(key) not in (False, 0, None) for key in ("locked", "primitiveLock", "lock")):
        raise ValueError("Cannot move a locked part or attribute.")
    x, y = body.get("x"), body.get("y")
    if x is None or y is None:
        raise ValueError("Incomplete placement coordinates.")
    ((new_x, new_y),) = motion.transform(((float(x) * MIL_TO_MM, float(y) * MIL_TO_MM),))
    body.update(x=_mil(new_x), y=_mil(new_y))
    if motion.angle:
        body["angle"] = (float(body.get("angle") or 0) + motion.angle) % 360


def _rewrite(raw, doc, moves, copper):
    """Preserve the original stream, including non-PCB records and mixed line endings."""
    lines = raw.splitlines(keepends=True)
    active = False
    end = None
    seen = set()
    found = set()
    ids = set()
    ticket = 0
    for n, kind, rid, payload in RecordReader(lines, strict=True):
        line = lines[n - 1]
        header = line.partition(b"||")[0]
        fields = json.loads(header)
        ticket = max(ticket, int(fields.get("ticket") or 0), int(fields.get("firstTicket") or 0))
        ids.add(str(rid))
        if kind == "DOCHEAD":
            _, head = decode_payload(payload)
            active = head.get("docType") == "PCB"
            if active:
                if end is not None or head.get("uuid") != doc.document_uuid:
                    raise ValueError("Expected a single PCB section.")
                if str(head.get("editVersion", "")).split(".")[0] not in {"3", "4"}:
                    raise ValueError("Only JLC Pro V3/V4 PCB records are supported.")
        if not active:
            continue
        end = n
        if kind not in ("COMPONENT", "ATTR") or not moves:
            continue
        if (kind, rid) in seen:
            raise ValueError("Ambiguous placement record history.")
        seen.add((kind, rid))
        tombstone, body = decode_payload(payload)
        if tombstone:
            continue
        component = kind == "COMPONENT"
        owner = rid if component else body.get("parentId")
        if owner not in moves:
            continue
        if component:
            found.add(owner)
        if not component and body.get("x") is None and body.get("y") is None:
            continue
        _transform(body, moves[owner])
        text = payload.decode("utf8").lstrip()
        _, pos = json.JSONDecoder().raw_decode(text)
        lines[n - 1] = header + b"||" + _json(body) + text[pos:].encode()
    if not end or found != moves.keys():
        raise ValueError("Incomplete PCB placement records.")
    if copper:
        eol = b"\r\n" if lines[end - 1].endswith(b"\r\n") else b"\n"
        extra = []
        for kind, body in copper:
            ticket += 1
            while f"e{ticket}" in ids:
                ticket += 1
            if ticket >= 2**53:
                raise ValueError("Exhausted safe ticket range.")
            header = _json(dict(type=kind, ticket=ticket, id=f"e{ticket}"))
            record = _json(dict(partitionId="", groupId=0, locked=False, zIndex=ticket, **body))
            extra.append(header + b"||" + record + b"|")
        lines.insert(end, (b"" if lines[end - 1].endswith(b"\n") else eol) + eol.join(extra) + eol)
    return b"".join(lines)


def _errors(path):
    return Counter(
        (f.code, f.record_type, f.record_id, f.message)
        for f in audit_jlc_project_format(path).findings
        if f.severity == "error"
    )


def _rounded(*values):
    return tuple(round(v, 7) for v in values)


def _geometry(board):
    result = Counter()
    for t in board.traces:
        result["LINE", t.net, t.layer, _rounded(*t.start_mm, *t.end_mm, t.width_mm)] += 1
    for v in board.vias:
        if not v.is_tht_pad:
            result[
                "VIA",
                v.net,
                v.start_layer,
                v.end_layer,
                _rounded(v.x_mm, v.y_mm, v.pad_mm, v.drill_mm),
            ] += 1
    for p in board.polygons:
        result[
            "FILL", p.net, p.layer, _ring(p.exterior_mm), tuple(_ring(h) for h in p.holes_mm)
        ] += 1
    return result


def _ring(points):
    return sh.normalize(sh.set_precision(sh.Polygon(points), 1e-7)).wkb


def _verify(before, after, plan, moves):
    if (
        before.nets != after.nets
        or before.stackup != after.stackup
        or before.outline != after.outline
    ):
        raise ValueError("Unexpected net, stackup or outline change.")
    if Counter(after.parse_warnings) - Counter(before.parse_warnings):
        raise ValueError("New parser diagnostics in copy.")
    by_ref = {}
    for a, b in zip(before.components, after.components, strict=True):
        if (a.component_id, a.refdes, a.layer, a.footprint) != (
            b.component_id,
            b.refdes,
            b.layer,
            b.footprint,
        ):
            raise ValueError("Component identity changed.")
        motion = moves.get(a.component_id)
        if motion:
            by_ref[a.refdes] = motion
            if (
                math.dist(motion.anchor_mm, (b.x_mm, b.y_mm)) > 1e-6
                or abs(math.remainder(b.angle_deg - a.angle_deg - motion.angle, 360)) > 1e-6
            ):
                raise ValueError(f"Pose readback mismatch for {a.refdes}.")
        elif a != b:
            raise ValueError("Unplanned placement change.")
    for a, b in zip(before.pads, after.pads, strict=True):
        motion = by_ref.get(a.refdes)
        xy = motion.transform(((a.x_mm, a.y_mm),))[0] if motion else (a.x_mm, a.y_mm)
        if (a.refdes, a.pin, a.net, a.layer) != (b.refdes, b.pin, b.net, b.layer) or math.dist(
            xy, (b.x_mm, b.y_mm)
        ) > 1e-6:
            raise ValueError(f"Pad readback mismatch for {a.refdes}.{a.pin}.")
    expected = _geometry(before)
    for row in plan.get("lines", []):
        pts = row["points_mm"]
        for a, b in zip(pts, pts[1:], strict=False):
            expected["LINE", row["net"], row["layer"], _rounded(*a, *b, row["width_mm"])] += 1
    for row in plan.get("vias", []):
        layers = before.copper_layers()
        expected[
            "VIA",
            row["net"],
            layers[0].name,
            layers[-1].name,
            _rounded(row["x_mm"], row["y_mm"], row["diameter_mm"], row["hole_mm"]),
        ] += 1
    for row in plan.get("fills", []):
        expected["FILL", row["net"], row["layer"], _ring(row["points_mm"]), ()] += 1
    if expected != _geometry(after):
        raise ValueError("Copper readback differs from the plan.")


def _write(snapshot, staged, plan, *, review=None):
    docs = pcb_documents(snapshot)
    if len(docs) != 1 or not docs[0].document_uuid:
        raise ValueError("A single PCB with a document UUID is required.")
    doc = docs[0]
    before = load_document(snapshot, doc)
    moves = _moves(before, plan)
    copper = _copper(before, plan)
    with _open_archive(snapshot) as src, zipfile.ZipFile(staged, "x") as dst:
        infos = src.infolist()
        _check_zip_archive_metadata(infos)
        if len(set(src.namelist())) != len(infos):
            raise ValueError("Duplicate ZIP members.")
        dst.comment = src.comment
        for info in infos:
            data = src.read(info)
            if info.filename == doc.member:
                data = _rewrite(data, doc, moves, copper)
            dst.writestr(copy(info), data)
    errors = _errors(snapshot)
    extra = _errors(staged) - errors
    if extra:
        raise ValueError(f"New JLC format errors: {sorted({k[0] for k in extra})}")
    if pcb_documents(staged) != docs:
        raise ValueError("PCB document identity changed.")
    after = load_document(staged, doc)
    _verify(before, after, plan, moves)
    counts = Counter(k for k, _ in copper)
    result = dict(
        pcb_uuid=doc.document_uuid,
        verified=True,
        counts=dict(
            moves=len(moves), lines=counts["LINE"], vias=counts["VIA"], fills=counts["FILL"]
        ),
        warnings=sorted({k[0] for k in errors}) + list(before.parse_warnings),
        native_drc="not_run",
        fill_kind="static",
    )
    if review is not None:
        result["local_review"] = review(before, after)
    return result


def write_layout_copy(source: Path, output: Path, plan: dict, *, review=None) -> dict:
    """Verify the saved source and publish a fresh local archive by exclusive hard link."""
    source, output = Path(source), Path(output)
    if source.suffix.lower() != ".epro2" or output.suffix.lower() != ".epro2":
        raise ValueError("Expected .epro2 input and output.")
    if output.exists() or output.is_symlink():
        raise ValueError("Output already exists. Choose a new file.")
    _fields(plan, "plan", {"source_sha256"}, _KINDS)
    digest = plan["source_sha256"]
    if not isinstance(digest, str) or not re.fullmatch("[0-9A-Fa-f]{64}", digest):
        raise ValueError("Invalid source_sha256.")
    sizes = [len(_items(plan.get(k, []), k, 10000)) for k in _KINDS]
    if not any(sizes):
        raise ValueError("Empty layout plan.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".layout-") as temp:
        snapshot = Path(temp) / "source.epro2"
        staged = Path(temp) / "result.epro2"
        shutil.copyfile(source, snapshot)
        if _digest(snapshot) != digest.lower() or not zipfile.is_zipfile(snapshot):
            raise ValueError("Source SHA256 mismatch or unsupported archive.")
        result = _write(snapshot, staged, plan, review=review)
        result.update(
            output=str(output), source_sha256=digest.lower(), output_sha256=_digest(staged)
        )
        if _digest(source) != digest.lower():
            raise ValueError("Source changed during layout copy.")
        os.link(staged, output)
    return result
