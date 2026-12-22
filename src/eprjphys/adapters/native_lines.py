"""Native reversible LINE groups. Match a unique source, never a nearest segment.

Both forward and inverse paths are checked against fresh primitive readbacks.
No global undo stack is consulted: a later command may belong to the engineer.
The journal is deliberately in memory only, never in analytics or on disk.
"""

from __future__ import annotations

from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.line_edits import (
    BIND_MM,
    fill_polygons,
    line_edits,
    line_values,
    parse_routes,
)


def native_args(patch, layer_id):
    def mil(segment):
        return [x / MIL_TO_MM for x in line_values(segment)] if segment else None

    routes = parse_routes(patch)
    fills = [
        [[pt[0] / MIL_TO_MM, pt[1] / MIL_TO_MM] for pt in ring]
        for r in routes
        for ring in r.chamfers
    ]
    anchors = [mil(r.source) for r in routes if r.source and r.is_fill_only]
    args = {
        "label": f"eprjphys:{patch.patch_id}",
        "kind": patch.kind.value,
        "net": patch.net,
        "layerId": layer_id,
        "tol": BIND_MM / MIL_TO_MM,
        "ops": [{"before": mil(a), "after": mil(b)} for a, b in line_edits(patch)],
    }
    if fills:
        args["fills"] = fills
    if anchors:
        args["anchors"] = anchors
    return args


# PCB_PrimitiveLine.modify returns a handle, NOT a fresh state. Check get(id)
# after every mutation, then check the whole group once more before committing.
LINE_SCRIPT = """
const p=__CLI__.args, api=eda.pcb_PrimitiveLine, doc=eda.pcb_Document;
const fillApi=eda.pcb_PrimitiveFill, mathPoly=eda.pcb_MathPolygon;
const pcb=await eda.dmt_Pcb.getCurrentPcbInfo();
if (!pcb?.uuid || (p.uuid && p.uuid!==pcb.uuid)) throw Error("Wrong PCB");
function geometry(line) {
    if (!line || line.getState_Net()!==p.net || line.getState_Layer()!==p.layerId)
        throw Error("LINE binding changed");
    return [line.getState_StartX(),line.getState_StartY(),
            line.getState_EndX(),line.getState_EndY(),line.getState_LineWidth()];
}
function same(a,b) {
    if (!a || !b) return a===b;
    const close=(i,j)=>Math.hypot(a[i]-b[j],a[i+1]-b[j+1])<=p.tol;
    return Math.abs(a[4]-b[4])<=p.tol &&
        ((close(0,0)&&close(2,2)) || (close(0,2)&&close(2,0)));
}
function buildPoly(pts) {
    if (!mathPoly || typeof mathPoly.createPolygon!=="function")
        throw Error("FILL polygon API unavailable");
    const tokens=[pts[0][0],pts[0][1],"L"];
    for (let i=1;i<pts.length;i++) tokens.push(pts[i][0],pts[i][1]);
    const shape=mathPoly.createPolygon(tokens);
    if (!shape || Array.isArray(shape)) throw Error("FILL polygon creation failed");
    return shape;
}
function stateOf(obj, getter, key) {
    if (!obj) return undefined;
    return typeof obj[getter]==="function" ? obj[getter]() : obj[key];
}
async function matches(id, geom) {
    const line=await api.get(id);
    if (!geom) return !line;
    return line && line.getState_PrimitiveId()===id && !line.getState_PrimitiveLock()
                && same(geometry(line),geom);
}
async function fillPresent(id) {
    if (!fillApi || typeof fillApi.get!=="function") return true;
    const f=await fillApi.get(id);
    if (!f) return false;
    const net=stateOf(f,"getState_Net","net");
    const layer=stateOf(f,"getState_Layer","layer");
    return net===p.net && layer===p.layerId;
}
async function fillAbsent(id) {
    if (!fillApi || typeof fillApi.get!=="function") return false;
    return !(await fillApi.get(id));
}
async function assertState(ops, key) {
    for (const op of ops) {
        if (!await matches(op.id,op[key])) throw Error("Stale or missing LINE");
    }
}
const reqFills=Array.isArray(p.fills)?p.fills:[];
const reqAnchors=Array.isArray(p.anchors)?p.anchors:[];
let rows, fillRows;
if (p.undo) {
    rows=p.ops.slice().reverse().map(r=>({id:r.id,before:r.after,after:r.before}));
    fillRows=reqFills.slice().reverse().map(r=>({id:r.id,points:r.points}));
    // Retry after a lost undo acknowledgement is safe only if every
    // original ID is back and every created LINE/FILL ID is already absent.
    let restored=true;
    for (const row of rows) {
        if (!await matches(row.id,row.after)) { restored=false; break; }
    }
    if (restored) {
        for (const f of fillRows) {
            if (!await fillAbsent(f.id)) { restored=false; break; }
        }
    }
    if (restored) {
        const res={applied:true,kind:p.kind,uuid:pcb.uuid,ops:rows};
        if (fillRows.length) res.fills=fillRows;
        return res;
    }
    await assertState(rows,"before");
    for (const f of fillRows) {
        if (!await fillPresent(f.id)) throw Error("Stale or missing FILL");
    }
} else {
    if (
        reqFills.length &&
        (!fillApi || typeof fillApi.create!=="function" || !mathPoly?.createPolygon)
    ) {
        throw Error("FILL API unavailable");
    }
    const all=await api.getAll(p.net,p.layerId);
    if (!Array.isArray(all)) throw Error("No LINE inventory");
    for (const anchor of reqAnchors) {
        const hits=all.filter(line=>same(geometry(line),anchor));
        if (hits.length!==1 || hits[0].getState_PrimitiveLock())
            throw Error("Missing, locked or ambiguous anchor LINE");
    }
    rows=p.ops.map(op=>{
        if (all.some(line=>same(geometry(line),op.after))) throw Error("Duplicate LINE");
        if (!op.before) return {...op,id:null};
        const hits=all.filter(line=>same(geometry(line),op.before));
        if (hits.length!==1 || hits[0].getState_PrimitiveLock())
            throw Error("Missing, locked or ambiguous LINE");
        const id=hits[0].getState_PrimitiveId();
        if (!id) throw Error("No LINE id");
        return {id,before:geometry(hits[0]),after:op.after};
    });
    fillRows=reqFills.map(points=>({id:null,points}));
}
const ids=rows.filter(r=>r.id).map(r=>r.id), bound=new Set(ids);
if (bound.size!==ids.length) throw Error("Duplicate LINE target");
const start=await doc.beginCommandGroup(p.label);
const group=start?.groupId ?? start;
if (!group || typeof group==="object") throw Error("No command group");
try {
    if (p.undo) {
        for (const f of fillRows) {
            if (!fillApi || typeof fillApi.delete!=="function") {
                throw Error("FILL delete unavailable");
            }
            if (!await fillApi.delete(f.id)) throw Error("FILL delete failed");
            if (typeof fillApi.get==="function" && !await fillAbsent(f.id)) {
                throw Error("FILL delete readback failed");
            }
        }
    }
    for (const row of rows) {
        if (row.before && !await matches(row.id,row.before)) throw Error("LINE changed");
        if (!row.after) {
            if (!await api.delete(row.id)) throw Error("LINE delete failed");
        } else if (!row.before) {
            const line=await api.create(p.net,p.layerId,...row.after,false);
            row.id=line?.getState_PrimitiveId();
            if (!row.id || bound.has(row.id)) throw Error("Invalid new LINE id");
            bound.add(row.id);
        } else {
            const [startX,startY,endX,endY,lineWidth]=row.after;
            await api.modify(row.id,{startX,startY,endX,endY,lineWidth});
        }
        if (!await matches(row.id,row.after)) throw Error("LINE readback failed");
    }
    if (!p.undo) {
        for (const f of fillRows) {
            const shape=buildPoly(f.points);
            let created;
            try {
                created=await fillApi.create(p.layerId,shape,p.net,0);
            } catch (_eFill) {
                created=await fillApi.create(p.layerId,shape,p.net,"solid");
            }
            const fid=stateOf(created,"getState_PrimitiveId","primitiveId");
            if (!fid || bound.has(fid) || stateOf(created,"getState_Net","net")!==p.net ||
                stateOf(created,"getState_Layer","layer")!==p.layerId) {
                throw Error("FILL create failed");
            }
            f.id=fid;
            bound.add(fid);
            if (!await fillPresent(fid)) throw Error("FILL readback failed");
        }
    }
    await assertState(rows,"after");
    if (await doc.commitCommandGroup(group)!==true) throw Error("LINE commit failed");
    const res={applied:true,kind:p.kind,uuid:pcb.uuid,ops:rows};
    if (fillRows.length) res.fills=fillRows;
    return res;
} catch (err) {
    if (await doc.rollbackCommandGroup(group)!==true) throw Error("LINE rollback failed");
    throw err;
}
"""


def undo_args(args, receipt):
    """Only accept a one-to-one, order-preserving, read-back native journal."""
    if (
        not isinstance(receipt, dict)
        or receipt.get("applied") is not True
        or receipt.get("kind") != args["kind"]
        or not isinstance(receipt.get("uuid"), str)
        or not receipt.get("uuid")
        or (args.get("uuid") and receipt["uuid"] != args["uuid"])
        or not isinstance(receipt.get("ops"), list)
        or len(receipt["ops"]) != len(args["ops"])
    ):
        raise ValueError("Missing LINE receipt")
    ids = set()
    for recorded, sent in zip(receipt["ops"], args["ops"], strict=True):
        if not isinstance(recorded, dict) or not {"before", "after"} <= recorded.keys():
            raise ValueError("Invalid LINE receipt row")
        ident = recorded.get("id")
        if (
            not isinstance(ident, str)
            or not ident
            or ident in ids
            or recorded["after"] != sent["after"]
        ):
            raise ValueError("Invalid LINE receipt")
        ids.add(ident)
        orig, actual = sent["before"], recorded["before"]
        if orig is None and actual is None:
            continue
        if (
            not orig
            or not isinstance(actual, list)
            or len(actual) != 5
            or not any(
                all(abs(x - y) <= args["tol"] for x, y in zip(coords, actual, strict=True))
                for coords in (orig, [orig[2], orig[3], orig[0], orig[1], orig[4]])
            )
        ):
            raise ValueError("Invalid LINE restoration coordinates")
    sent_fills = args.get("fills") or []
    rec_fills = receipt.get("fills") or []
    if sent_fills:
        if not isinstance(rec_fills, list) or len(rec_fills) != len(sent_fills):
            raise ValueError("Missing FILL receipt")
        for recorded, sent in zip(rec_fills, sent_fills, strict=True):
            if not isinstance(recorded, dict):
                raise ValueError("Invalid FILL receipt row")
            fid = recorded.get("id")
            if (
                not isinstance(fid, str)
                or not fid
                or fid in ids
                or recorded.get("points") != sent
            ):
                raise ValueError("Invalid FILL receipt")
            ids.add(fid)
    out = dict(args, uuid=receipt["uuid"], ops=receipt["ops"], undo=True)
    if sent_fills:
        out["fills"] = rec_fills
    return out


def require_inverse(args, receipt):
    """The editor must confirm the exact reverse ID order on the same PCB."""
    expected = [
        {"id": op["id"], "before": op["after"], "after": op["before"]}
        for op in reversed(args["ops"])
    ]
    sent_fills = args.get("fills") or []
    expected_fills = [{"id": f["id"], "points": f["points"]} for f in reversed(sent_fills)]
    if (
        not isinstance(receipt, dict)
        or receipt.get("applied") is not True
        or receipt.get("uuid") != args["uuid"]
        or receipt.get("kind") != args["kind"]
        or receipt.get("ops") != expected
        or (sent_fills and receipt.get("fills") != expected_fills)
    ):
        raise ValueError("LINE recovery not confirmed")


def require_lines(board, patch, *, edited):
    """Never report success if a saved bevel or fill is absent, split or duplicated."""
    from shapely.geometry import Polygon

    from eprjphys.patching.line_edits import same_line

    def count(t):
        return sum(same_line(t, line) and line.editable for line in board.traces)

    for old, new in line_edits(patch):
        if count(new) != int(edited) or (old and count(old) != int(not edited)):
            raise ValueError("Saved LINEs differ from the verified geometry")
    fills = fill_polygons(patch)
    if fills:
        board_polys = [
            (p.net, p.layer, Polygon(p.exterior_mm))
            for p in board.polygons
            if len(p.exterior_mm) >= 3
        ]
        for target_fill in fills:
            t_poly = Polygon(target_fill.exterior_mm)
            hits = sum(
                1
                for p_net, p_layer, b_poly in board_polys
                if p_net == target_fill.net
                and p_layer == target_fill.layer
                and b_poly.is_valid
                and t_poly.is_valid
                and t_poly.symmetric_difference(b_poly).area <= 1e-4
            )
            if hits != int(edited):
                raise ValueError("Saved FILLs differ from the verified geometry")
