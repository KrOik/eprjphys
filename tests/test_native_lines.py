"""Exercise the native JS against an in-memory editor, not a user's open PCB."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace

import pytest

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter,
    LcedaResponse,
    LcedaValidationError,
    _build_patch_invoke_script,
)
from eprjphys.adapters.native_lines import LINE_SCRIPT, undo_args
from eprjphys.core.ir import TraceSegment
from eprjphys.patching.gate import PatchGate
from eprjphys.patching.joint_synthesis import plan_joint_synthesis
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from test_crowd_patching import PORTS, coupon, propose
from test_crowd_patching import isolated as isolated

# Exercise the retained widening/undo path only against this in-memory editor.
pytestmark = pytest.mark.usefixtures("isolated", "enable_trace_widening")

# A modify handle remains stale by design. Only a new get(id) sees the changes.
_EDITOR = r"""
const assert=require("node:assert/strict");
const {code,args}=JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const run=new (Object.getPrototypeOf(async()=>{}).constructor)("eda","__CLI__",code);
let lines=new Map(), fills=new Map(), snapshot, fillSnap, events=[];
let next=1, nextFill=1, lock=false, corrupt=false;
let previous=args.ops.find(op=>op.before)?.before || args.anchors?.[0];
if (previous) {
    const [a,b,c,d,w]=previous;
    lines.set("orig",[c,d,a,b,w]); // source drawn with the opposite orientation
}
const seed=new Map(lines), seedFills=new Map(fills);
function handle(id) {
    if (!lines.has(id)) return;
    const [a,b,c,d,w]=lines.get(id);
    return {
        getState_PrimitiveId:()=>id, getState_PrimitiveLock:()=>lock,
        getState_Layer:()=>args.layerId, getState_Net:()=>args.net,
        getState_StartX:()=>a, getState_StartY:()=>b,
        getState_EndX:()=>c, getState_EndY:()=>d,
        getState_LineWidth:()=>w,
    };
}
function fillHandle(id) {
    if (!fills.has(id)) return;
    const f=fills.get(id);
    return {
        getState_PrimitiveId:()=>id,
        getState_Layer:()=>f.layer,
        getState_Net:()=>f.net,
        getState_FillMode:()=>f.mode,
    };
}
const eda={
    dmt_Pcb:{getCurrentPcbInfo:()=>({uuid:"target"})},
    pcb_Document:{
        beginCommandGroup:()=>{
            snapshot=new Map(lines); fillSnap=new Map(fills);
            events.push("begin"); return {groupId:"G"};
        },
        commitCommandGroup:g=>{assert.equal(g,"G");events.push("commit");return true;},
        rollbackCommandGroup:g=>{
            assert.equal(g,"G");lines=snapshot;fills=fillSnap;events.push("rollback");return true;
        },
    },
    pcb_MathPolygon:{
        createPolygon:tokens=>({tokens}),
    },
    pcb_PrimitiveFill:{
        get:fillHandle,
        create:(layer,shape,net,mode)=>{
            assert.equal(layer,args.layerId);assert.equal(net,args.net);assert.equal(mode,0);
            assert.ok(shape && Array.isArray(shape.tokens));
            const id="fill"+nextFill++;
            fills.set(id,{layer,net,mode,tokens:shape.tokens});
            events.push("+"+id);
            return fillHandle(id);
        },
        delete:id=>{events.push("-"+id);return fills.delete(id);},
    },
    pcb_PrimitiveLine:{
        get:handle,
        getAll:(n,l)=>{assert.equal(n,args.net);assert.equal(l,args.layerId);
                       return [...lines.keys()].map(handle);},
        create:(n,l,x,y,u,v,w,locked)=>{
            assert.equal(n,args.net);assert.equal(l,args.layerId);assert.equal(locked,false);
            const id="new"+next++;
            lines.set(id,[x,y,u,v,w+(corrupt ? .1 : 0)]);
            events.push("+"+id);
            return handle(id);
        },
        modify:(id,s)=>{
            const old=handle(id);
            lines.set(id,[s.startX,s.startY,s.endX,s.endY,s.lineWidth]);
            events.push("="+id);
            return old;
        },
        delete:id=>{events.push("-"+id);return lines.delete(id);},
    }
};
(async()=>{
    await assert.rejects(run(eda,{args:{...args,uuid:"different"}}),/Wrong PCB/);
    if(previous){
        lock=true;
        await assert.rejects(run(eda,{args}),/locked/);
        lock=false;
        lines.set("twin",previous);
        await assert.rejects(run(eda,{args}),/ambiguous/);
        lines.delete("twin");
    }
    assert.deepEqual(events,[]);
    const receipt=await run(eda,{args});
    assert.equal(lines.size,args.ops.length || 1);
    assert.equal(fills.size,(args.fills || []).length);
    for(const row of receipt.ops)assert.deepEqual(lines.get(row.id),row.after);
    const inverse={...args,undo:true,uuid:receipt.uuid,ops:receipt.ops};
    if (receipt.fills) inverse.fills=receipt.fills;
    if (receipt.ops.length) {
        const first=receipt.ops[0];
        lines.set(first.id,[0,0,1,1,1]);
        await assert.rejects(run(eda,{args:inverse}),/Stale/);
        lines.set(first.id,first.after);
    }
    await run(eda,{args:inverse});
    assert.deepEqual(lines,seed);
    assert.deepEqual(fills,seedFills);
    const success=events.slice();
    await run(eda,{args:inverse});
    assert.deepEqual(events,success);
    if (args.ops.some(op=>!op.before)) {
        corrupt=true;
        await assert.rejects(run(eda,{args}),/readback/);
        assert.equal(events.at(-1),"rollback");
        assert.deepEqual(lines,seed);
        assert.deepEqual(fills,seedFills);
    }
    process.stdout.write(JSON.stringify({success,receipt}));
})().catch(err=>{console.error(err);process.exitCode=1;});
"""


@pytest.mark.node
@pytest.mark.parametrize("kind", ["track", "neck"])
def test_js_readback_and_exact_reverse_operations(kind):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed only for the native script contract")
    (patch,) = propose(coupon(kind)).patches
    code, args = _build_patch_invoke_script(patch)
    completed = subprocess.run(
        [node, "-e", _EDITOR],
        input=json.dumps(dict(code=code, args=args)),
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    inverse = undo_args(args, result["receipt"])
    assert inverse["undo"] and inverse["uuid"] == "target"
    n_new = sum(1 for op in args["ops"] if op["before"] is None)
    has_mod = any(op["before"] is not None for op in args["ops"])
    n_fills = len(args.get("fills") or ())
    adds = [
        *(f"+new{i}" for i in range(1, n_new + 1)),
        *(["=orig"] if has_mod else []),
        *(f"+fill{i}" for i in range(1, n_fills + 1)),
    ]
    reverse = [
        *(f"-fill{i}" for i in range(n_fills, 0, -1)),
        *(["=orig"] if has_mod else []),
        *(f"-new{i}" for i in range(n_new, 0, -1)),
    ]
    assert result["success"] == ["begin", *adds, "commit", "begin", *reverse, "commit"]


WARNING = DrcIssue("clearance", "warning", "baseline", 1.0001, 2.0, "Top")
MOVED = replace(WARNING, x_mm=1.0002)


class MemoryEditor:
    def __init__(self, reports):
        self.reports = iter(reports)
        self.calls = []
        self.edited = False

    def run_detailed_drc(self, sid):
        return next(self.reports)

    def invoke(self, sid, api_name, *, args, code):
        assert sid == "editor" and code == LINE_SCRIPT
        self.calls.append(api_name)
        if args.get("undo"):
            assert self.edited and args["uuid"] == "target"
            self.edited = False
            rows = [
                dict(id=op["id"], before=op["after"], after=op["before"])
                for op in reversed(args["ops"])
            ]
            fills = [
                dict(id=f["id"], points=f["points"]) for f in reversed(args.get("fills") or ())
            ]
        else:
            assert not self.edited
            self.edited = True
            rows = [dict(op, id=str(i)) for i, op in enumerate(args["ops"])]
            fills = [dict(id=f"f{i}", points=pts) for i, pts in enumerate(args.get("fills") or ())]
        payload = dict(applied=True, uuid="target", ops=rows, kind=args["kind"])
        if fills:
            payload["fills"] = fills
        return LcedaResponse(True, payload)

    def save_document(self, sid):
        return True

    def rebuild_copper_pours(self, sid):
        return 1


def checked_adapter(client, board, patch):
    after, summary = apply_patches_to_geometry(board, [patch])
    assert not summary.skipped_patches
    return LcedaCliAdapter(
        client, session_id="editor", line_readback=lambda: after if client.edited else board
    )


@pytest.mark.parametrize("kind", ["track", "neck"])
@pytest.mark.parametrize("api", ["transactional", "gate"])
def test_same_count_warning_change_rolls_back_and_recovery_is_idempotent(kind, api):
    before = DrcReport(True, [WARNING])
    client = MemoryEditor([before, DrcReport(True, [MOVED]), before])
    (p,) = propose(coupon(kind)).patches
    adapter = checked_adapter(client, coupon(kind), p)
    if api == "gate":
        result = PatchGate(adapter).execute(p, geometric_passed=True)
        assert result.blocking_issues == [MOVED]
    else:
        result = adapter.apply_patch_transactionally(p)
        assert result.rollback_verified and result.new_drc_issues == [MOVED]
    assert result.status == "rolled_back" and not client.edited
    adapter.rollback_patch(p)
    assert client.calls == [f"patch:{p.kind.value}", "patch:reverse_lines"]


def test_untrusted_baseline_or_ledger_never_mutates():
    (p,) = propose(coupon()).patches
    client = MemoryEditor([DrcReport(False, [])])
    gate = PatchGate(LcedaCliAdapter(client, session_id="editor"))
    assert gate.execute(replace(p, params={})).status == "blocked"
    assert gate.execute(p, geometric_passed=False).status == "blocked"
    assert gate.execute(p).status == "blocked"
    assert not client.calls


def test_ambiguous_restoration_isolates_and_stale_journal_is_not_executed():
    before = DrcReport(True, [WARNING])
    client = MemoryEditor([before, DrcReport(True, [WARNING, WARNING]), DrcReport(True, [])])
    (p,) = propose(coupon()).patches
    adapter = checked_adapter(client, coupon(), p)
    gate = PatchGate(adapter)
    assert gate.execute(p).status == "uncertain"
    assert gate.guard.is_isolated(gate.target_id)
    assert gate.execute(p).status == "blocked"
    assert len(client.calls) == 2
    client = MemoryEditor([before, before])
    adapter = checked_adapter(client, coupon(), p)
    assert adapter.apply_patch_transactionally(p).status == "applied"
    with pytest.raises(LcedaValidationError, match="Stale"):
        adapter.rollback_patch(replace(p, net="CLK"))
    assert client.edited
    adapter.rollback_patch(p)
    assert not client.edited


def test_joint_native_full_fingerprint_requires_every_bevel():
    b = coupon()
    cfg = dict(
        dx_mm=0.2,
        budget={"W": 1},
        candidates={"widths": [dict(trace_index=0, target_width_mm=0.6)]},
    )
    plan = plan_joint_synthesis(b, PORTS, cfg)
    before = DrcReport(True, [WARNING])
    client = MemoryEditor([before, DrcReport(True, [MOVED]), before])
    gate = PatchGate(checked_adapter(client, b, plan.patches[0]))
    after, _ = apply_patches_to_geometry(b, plan.patches)

    def read():
        return after if client.edited else b

    result = plan.commit(gate, read)
    assert result["status"] == "rolled_back" and result["native_drc"] == "fail"
    assert read() == b and not gate.guard.is_isolated(gate.target_id)
    client.reports = iter([before])
    after.traces.pop()
    result = plan.commit(gate, read)
    assert result["status"] == "uncertain" and gate.guard.is_isolated(gate.target_id)
    assert client.edited  # never blindly undo a mismatched board


def test_missing_receipt_stops_later_writes():
    class LostReply(MemoryEditor):
        def invoke(self, *args, **kwargs):
            super().invoke(*args, **kwargs)
            return LcedaResponse(True, {"applied": True})

    b = coupon()
    (p,) = propose(b).patches
    client = LostReply([DrcReport(True)])
    adapter = checked_adapter(client, b, p)
    for _ in range(2):
        assert adapter.apply_patch_transactionally(p).status == "uncertain"
    assert len(client.calls) == 1 and client.edited
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.apply_patch(p)


def test_no_active_geometry_reader_no_line_write():
    (p,) = propose(coupon()).patches
    client = MemoryEditor([DrcReport(True)])
    adapter = LcedaCliAdapter(client, session_id="editor")
    with pytest.raises(LcedaValidationError, match="geometry"):
        adapter.apply_patch(p)
    assert not client.calls


@pytest.mark.node
def test_mode_a_pure_fill_bridge_native_script_and_undo():
    """CLI/MCP LINE_SCRIPT applies and cleanly undoes Mode A pure-fill teardrop bridges."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed only for the native script contract")
    b = coupon()
    b.vias = []
    b.pads = [
        replace(b.pads[0], x_mm=2.0, y_mm=3.0, width_mm=1.0, height_mm=1.0),
        replace(b.pads[1], x_mm=3.8, y_mm=3.0, width_mm=0.8, height_mm=0.32),
    ]
    b.traces = [TraceSegment("PWR", "Top", (2.0, 3.0), (3.8, 3.0), 0.2)]
    (patch,) = propose(b, xy=(2.9, 3.0)).patches
    code, args = _build_patch_invoke_script(patch)
    assert args["ops"] == [] and len(args["fills"]) == 1 and len(args["anchors"]) == 1
    completed = subprocess.run(
        [node, "-e", _EDITOR],
        input=json.dumps(dict(code=code, args=args)),
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["success"] == ["begin", "+fill1", "commit", "begin", "-fill1", "commit"]
    inverse = undo_args(args, result["receipt"])
    assert inverse["undo"] and len(inverse["fills"]) == 1


@pytest.mark.node
def test_mode_a_undo_deletes_fill_when_fill_get_api_absent():
    """Without pcb_PrimitiveFill.get, Mode A undo must still call delete (never exit early)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed only for the native script contract")
    b = coupon()
    b.vias = []
    b.pads = [
        replace(b.pads[0], x_mm=2.0, y_mm=3.0, width_mm=1.0, height_mm=1.0),
        replace(b.pads[1], x_mm=3.8, y_mm=3.0, width_mm=0.8, height_mm=0.32),
    ]
    b.traces = [TraceSegment("PWR", "Top", (2.0, 3.0), (3.8, 3.0), 0.2)]
    (patch,) = propose(b, xy=(2.9, 3.0)).patches
    code, args = _build_patch_invoke_script(patch)
    no_get_editor = r"""
const assert=require("node:assert/strict");
const {code,args}=JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const run=new (Object.getPrototypeOf(async()=>{}).constructor)("eda","__CLI__",code);
const [a,b,c,d,w]=args.anchors[0];
const lines=new Map([["orig",[a,b,c,d,w]]]);
const fills=new Map();
let nextFill=1;
const events=[];
const lineHandle=id=>{
    const [sx,sy,ex,ey,lw]=lines.get(id);
    return {
        getState_PrimitiveId:()=>id, getState_PrimitiveLock:()=>false,
        getState_Layer:()=>args.layerId, getState_Net:()=>args.net,
        getState_StartX:()=>sx, getState_StartY:()=>sy,
        getState_EndX:()=>ex, getState_EndY:()=>ey, getState_LineWidth:()=>lw,
    };
};
const eda={
    dmt_Pcb:{getCurrentPcbInfo:()=>({uuid:"target"})},
    pcb_Document:{
        beginCommandGroup:()=>({groupId:"G"}),
        commitCommandGroup:()=>true,
        rollbackCommandGroup:()=>true,
    },
    pcb_MathPolygon:{createPolygon:tokens=>({tokens})},
    pcb_PrimitiveLine:{
        get:id=>lines.has(id)?lineHandle(id):null,
        getAll:()=>[...lines.keys()].map(lineHandle),
    },
    pcb_PrimitiveFill:{
        // Deliberately omit .get to verify Mode A undo still deletes the fill.
        create:(layer,shape,net,mode)=>{
            const id="fill"+nextFill++;
            fills.set(id,{layer,net,mode});
            events.push("+"+id);
            return {primitiveId:id,layer,net};
        },
        delete:id=>{events.push("-"+id); return fills.delete(id);},
    },
};
(async()=>{
    const receipt=await run(eda,{args});
    assert.equal(fills.size,1);
    const inv={...args,undo:true,uuid:receipt.uuid,ops:receipt.ops,fills:receipt.fills};
    await run(eda,{args:inv});
    assert.equal(fills.size,0);
    assert.deepEqual(events,["+fill1","-fill1"]);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
    completed = subprocess.run(
        [node, "-e", no_get_editor],
        input=json.dumps(dict(code=code, args=args)),
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
