import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli import (
    LCEDA_API_METHODS,
    LcedaCliAdapter,
    LcedaCliError,
    LcedaCliTimeoutError,
    LcedaValidationError,
    _build_patch_invoke_script,
    _saved_stub_is_connected,
)
from eprjphys.core.ir import TraceSegment
from eprjphys.patching.models import AdditivePatch, PatchKind


def batch():
    return [
        AdditivePatch(
            "p",
            PatchKind.ADD_PAD_VIA,
            "GND",
            "Top->Bottom",
            dict(
                x_mm=2,
                y_mm=2,
                pad_mm=0.6,
                drill_mm=0.3,
                stub_layer="Top",
                stub_width_mm=0.3,
                stub_points_mm=[(1, 1.5), (1.5, 2), (2, 2)],
            ),
        ),
        AdditivePatch(
            "s",
            PatchKind.ADD_STITCHING_VIA,
            "GND",
            "Top->Bottom",
            dict(x_mm=8, y_mm=5, pad_mm=0.6, drill_mm=0.3),
        ),
    ]


class MockClient:
    def __init__(self, path, x, y):
        self.path = path
        self.log = []
        self.reports = iter(
            [
                DrcReport(True),
                DrcReport(False, [DrcIssue("clearance", "error", "clearance", x, y)]),
                DrcReport(True),
            ]
        )

    def invoke(self, sid, api, **kw):
        self.log.append(api)
        if api == "patch:stitch_batch":
            self.path.write_bytes(b"transient")
            return SimpleNamespace(value={"groupId": "g"})
        return SimpleNamespace(value=True)

    def run_detailed_drc(self, sid):
        return next(self.reports)

    def rebuild_copper_pours(self, sid):
        self.log.append("repour")

    def save_document(self, sid):
        self.log.append("save")
        self.path.write_bytes(b"saved")
        return True

    def validate_format(self, path):
        return SimpleNamespace(ok=True)


@pytest.mark.parametrize(
    ("coords", "pruned"), [((8, 5), "s"), ((1, 1.5), "p"), ((42, 80), None), ((None, None), None)]
)
def test_native_prune(tmp_path, coords, pruned):
    path = tmp_path / "copy.epcb2"
    path.write_bytes(b"original")
    client = MockClient(path, *coords)
    adapter = LcedaCliAdapter(client, epcb2_path=path, session_id="owned")
    result = adapter.apply_batch_patches_with_prune(batch())
    assert client.log.count("eda.pcb_Document.rollbackCommandGroup") == 1
    if pruned:
        assert result["pruned_ids"] == [pruned] and result["new_errors"] == 0
        assert client.log.count("repour") == 2 and client.log.count("save") == 1
        assert client.log.count("eda.pcb_Document.commitCommandGroup") == 1
        assert path.read_bytes() == b"saved"
    else:
        assert result["rollback_verified"] and path.read_bytes() == b"original"
        assert "save" not in client.log


def test_merged_stub_readback_requires_full_copper_on_correct_layer_and_net():
    patch = batch()[0]
    patch.params["stub_points_mm"] = [(1, 2), (2, 2)]
    board = SimpleNamespace(traces=[])
    assert not _saved_stub_is_connected(board, patch)
    for net, layer, width in (("GND", "Bottom", 0.5), ("VCC", "Top", 0.5), ("GND", "Top", 0.2)):
        board.traces.append(TraceSegment(net, layer, (0, 2), (3, 2), width))
    assert not _saved_stub_is_connected(board, patch)
    board.traces.append(TraceSegment("GND", "Top", (0, 2), (1.5, 2), 0.5))
    assert not _saved_stub_is_connected(board, patch)
    board.traces.append(TraceSegment("GND", "Top", (3, 2), (1.5, 2), 0.5))
    assert _saved_stub_is_connected(board, patch)


def test_missing_native_line_rolls_back_partial_fanout_before_retry(tmp_path):
    class MissingLineClient(MockClient):
        def invoke(self, sid, api, **kw):
            response = super().invoke(sid, api, **kw)
            if api == "patch:stitch_batch" and self.log.count(api) == 1:
                response.value["missingStubs"] = [0]
            return response

    path = tmp_path / "copy.epcb2"
    path.write_bytes(b"original")
    client = MissingLineClient(path, 0, 0)
    client.reports = iter([DrcReport(True), DrcReport(True)])
    adapter = LcedaCliAdapter(client, epcb2_path=path, session_id="owned")
    result = adapter.apply_batch_patches_with_prune(batch())
    assert result["applied_ids"] == ["s"] and result["pruned_ids"] == ["p"]
    assert result["violations"][0]["rule"] == "STUB_READBACK_FAILED"
    assert client.log[:3] == [
        "patch:stitch_batch",
        "eda.pcb_Document.rollbackCommandGroup",
        "patch:stitch_batch",
    ]
    assert client.log.count("repour") == client.log.count("save") == 1


def test_batch_activates_pcb_after_embedded_library_headers(tmp_path):
    path = tmp_path / "multi.epcb2"
    symbol = b'{"type":"DOCHEAD"}||{"docType":"SYMBOL","uuid":"library"}|\n'
    pcb = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"active-board"}|\n'
    requests = []

    def invoke(sid, api, *, args, code):
        requests.append(args["uuid"])
        return SimpleNamespace(value=True)

    adapter = LcedaCliAdapter(SimpleNamespace(invoke=invoke), epcb2_path=path)
    snapshot = SimpleNamespace(path=path, content=symbol * 15 + pcb)
    adapter._activate_batch_target("test", snapshot)
    assert requests == ["active-board"]
    for data in (symbol, pcb + pcb):
        snapshot.content = data
        with pytest.raises(LcedaValidationError):
            adapter._activate_batch_target("test", snapshot)
    assert requests == ["active-board"]


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_javascript_native_creation_and_retry(tmp_path):
    code, args = _build_patch_invoke_script(batch()[0])
    assert _build_patch_invoke_script(batch()[1])[1]["viaType"] == 2
    assert args["viaType"] == 0
    harness = tmp_path / "batch.cjs"
    harness.write_text(
        """
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const source=fs.readFileSync(process.argv[2],'utf8');
const calls=[], old={ruleName:'old',position:{x:0,y:0}};
let reports=[{violations:[old]}, {violations:[old,
 {ruleName:'clearance',position:{x:400,y:400}}]}, {violations:[old]}];
const primitive=()=>({getState_PrimitiveId:()=>String(calls.length)});
const eda={
 pcb_Document:{beginCommandGroup:async()=>({groupId:'group'}),
  commitCommandGroup:async()=>calls.push('commit'),
  rollbackCommandGroup:async()=>calls.push('rollback')},
 pcb_Drc:{checkDetailed:async()=>reports.shift()},
 pcb_PrimitiveLine:{create:async(...a)=>{calls.push(['line',...a]);return primitive();}},
 pcb_PrimitiveVia:{create:async(...a)=>{calls.push(['via',...a]);return primitive();}},
 pcb_PrimitivePour:{rebuildAllCopperRegions:async()=>calls.push('pour')}
};
(async()=>{
 const ctx=vm.createContext({eda});
 const mod=vm.runInContext(source+';eprjphysTaskModule',ctx);
 const pad={kind:'add_pad_via',net:'GND',patch_id:'p',x_mil:80,y_mil:80,hole_mil:12,
  diameter_mil:24,layer_id:1,stub_width_mil:10,stub_points_mil:[[60,70],[70,80],[80,80]]};
 const stitch={...pad,kind:'add_stitching_via',patch_id:'s',x_mil:400,y_mil:400,
  stub_points_mil:undefined};
 const run=()=>mod.handlers['/bridge/eprjphys/apply-patches']({patches:[pad,stitch]});
 const result=await run();
 assert.equal(result.committed,true);
 assert.equal(result.appliedCount,1);
 assert.equal(result.prunedCount,1);
 assert.equal(result.results[0].primitiveIds.length,3);
 assert.equal(calls.filter(c=>c==='rollback').length,1);
 assert.equal(calls.filter(c=>c==='commit').length,1);
 assert.deepEqual(calls.filter(c=>c[0]==='via').map(c=>c[6]),[0,2,0]);
 assert.equal(calls.filter(c=>c[0]==='line').length,4);
 reports=[{violations:[]},{state:'incomplete',violations:[]}];
 assert.equal((await run()).committed,false);
 reports=[{violations:[]},{violations:[{ruleName:'connectivity'}]}];
 assert.equal((await run()).committed,false);
 const cli=new (Object.getPrototypeOf(async()=>{}).constructor)('eda','__CLI__',
 """
        + json.dumps(code)
        + """);
 const created=await cli(eda,{args:"""
        + json.dumps(args)
        + """});
 assert.equal(created.primitiveIds.length,3);
 // One committed group per successful surface (extension and single-patch CLI).
 assert.equal(calls.filter(c=>c==='commit').length,2);
 reports=[{violations:[]},{violations:[]}];
 eda.pcb_PrimitiveLine.get=async()=>undefined;
 const partial=await run();
 assert.equal(partial.committed,true);
 assert.equal(partial.appliedCount,1);
 assert.equal(partial.results[0].reason,'STUB_READBACK_FAILED');
 assert.equal(partial.results[1].status,'applied');
 delete eda.pcb_PrimitiveLine.get;
 reports=[{violations:[]}];
 eda.pcb_PrimitiveVia.create=async()=>undefined;
 assert.equal((await run()).committed,false);
 assert.equal(calls.at(-1),'rollback');
 reports=[{violations:[]}];
 eda.pcb_PrimitiveLine.create=async()=>undefined;
 assert.equal((await run()).committed,false);
 assert.equal(calls.at(-1),'rollback');
 reports=[{violations:[]}];
 eda.pcb_Document.beginCommandGroup=async()=>({});
 assert.equal((await run()).committed,false);
 assert.equal(calls.filter(c=>c==='commit').length,3);
})().catch(err=>{console.error(err);process.exitCode=1});
""",
        encoding="utf-8",
    )
    module = Path(__file__).resolve().parents[1] / "jlc-extension" / "task_module.js"
    subprocess.run(["node", str(harness), str(module)], check=True, timeout=20)


def test_batch_prune_returns_uncertain_and_isolates_on_failed_undo_or_restore(
    tmp_path, monkeypatch
):
    path = tmp_path / "copy.epcb2"
    path.write_bytes(b"original")

    # 1. Failed editor undo after commit/save failure -> status="uncertain", adapter isolated
    class SaveAndUndoFailClient(MockClient):
        def __init__(self, p):
            super().__init__(p, 0, 0)
            self.reports = iter([DrcReport(True), DrcReport(True)])

        def save_document(self, sid):
            self.log.append("save")
            return False

        def invoke(self, sid, api, **kw):
            if api == "eda.pcb_Document.undoLastCommandGroup":
                self.log.append(api)
                return SimpleNamespace(value=False)
            return super().invoke(sid, api, **kw)

    client1 = SaveAndUndoFailClient(path)
    adapter1 = LcedaCliAdapter(client1, epcb2_path=path, session_id="live")
    res1 = adapter1.apply_batch_patches_with_prune(batch())
    assert res1["status"] == "uncertain"
    assert res1["editor_rollback"] is False
    assert res1["rollback_verified"] is False
    calls_before = len(client1.log)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter1.apply_batch_patches_with_prune(batch())
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter1.apply_patch(batch()[0])
    assert adapter1.apply_patch_transactionally(batch()[0]).status == "uncertain"
    assert len(client1.log) == calls_before

    # 2. Failed disk restore (PermissionError) -> status="uncertain", adapter isolated
    path.write_bytes(b"original")
    client2 = MockClient(path, 42, 80)
    adapter2 = LcedaCliAdapter(client2, epcb2_path=path, session_id="owned")

    def _raise_perm(src, dst):
        raise PermissionError("Locked")

    monkeypatch.setattr("eprjphys.adapters.lceda_cli.os.replace", _raise_perm)
    res2 = adapter2.apply_batch_patches_with_prune(batch())
    assert res2["status"] == "uncertain"
    assert res2["rollback_verified"] is False
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter2.apply_batch_patches_with_prune(batch())


@pytest.mark.parametrize("failure_mode", ["timeout", "missing_group_id"])
def test_batch_prune_fences_unconfirmed_stitch_batch_and_blocks_retries(
    tmp_path: Path, failure_mode: str
) -> None:
    path = tmp_path / f"batch_{failure_mode}.epcb2"
    original_bytes = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u-batch"}|\n'
    path.write_bytes(original_bytes)

    class UnconfirmedBatchClient(MockClient):
        def __init__(self, p: Path) -> None:
            super().__init__(p, 0, 0)
            self.reports = iter([DrcReport(True)])
            self.aborted: list[str] = []
            self.closed: list[str] = []

        def open_session(self, project_path, *, headless=True) -> str:
            self.log.append("open_session")
            return "owned-batch-1"

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.closed.append(sid)
            self.log.append("close_session")
            return True

        def abort_session(self, sid: str) -> bool:
            self.aborted.append(sid)
            self.log.append("abort_session")
            return True

        def invoke(self, sid, api, **kw):
            self.log.append(api)
            if api == "stitch:activate":
                return SimpleNamespace(value=True)
            if api == "patch:stitch_batch":
                if failure_mode == "timeout":
                    raise LcedaCliTimeoutError("stitch_batch timed out mid-flight")
                return SimpleNamespace(value={"missingStubs": []})
            return SimpleNamespace(value=True)

    # 1. External session: uncertain, no blind undo, follow-up writes blocked
    ext_client = UnconfirmedBatchClient(path)
    ext_adapter = LcedaCliAdapter(ext_client, epcb2_path=path, session_id="live-ext")
    res_ext = ext_adapter.apply_batch_patches_with_prune(batch())
    assert res_ext["status"] == "uncertain"
    assert res_ext["rollback_verified"] is False
    assert res_ext["editor_rollback"] is False
    assert ext_adapter._uncertain is True
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] not in ext_client.log
    assert "eda.pcb_Document.rollbackCommandGroup" not in ext_client.log
    assert path.read_bytes() == original_bytes

    calls_before = len(ext_client.log)
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        ext_adapter.apply_batch_patches_with_prune(batch())
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        ext_adapter.apply_patch(batch()[0])
    assert ext_adapter.apply_patch_transactionally(batch()[0]).status == "uncertain"
    assert len(ext_client.log) == calls_before

    # 2. Owned session: timeout uses abort_session (not close_session) and still marks uncertain
    owned_client = UnconfirmedBatchClient(path)
    owned_adapter = LcedaCliAdapter(owned_client, project_path=path, epcb2_path=path)
    res_owned = owned_adapter.apply_batch_patches_with_prune(batch())
    assert "patch:stitch_batch" in owned_client.log
    assert res_owned["status"] == "uncertain"
    assert res_owned["rollback_verified"] is False
    assert res_owned["editor_rollback"] is False
    assert owned_adapter._uncertain is True
    assert owned_adapter.session_id is None
    if failure_mode == "timeout":
        assert owned_client.aborted == ["owned-batch-1"]
        assert owned_client.closed == []
    else:
        assert owned_client.closed == ["owned-batch-1"]


def test_batch_prune_owned_session_teardown_failure_marks_uncertain(tmp_path: Path) -> None:
    path = tmp_path / "owned_teardown_fail.epcb2"
    path.write_bytes(b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u-td"}|\n')

    class TeardownFailClient(MockClient):
        def __init__(self, p: Path) -> None:
            super().__init__(p, 0, 0)
            self.close_calls = 0
            self.abort_calls = 0

        def open_session(self, project_path, *, headless=True) -> str:
            self.log.append("open_session")
            return "owned-td-1"

        def close_session(self, sid: str, *, destroy: bool = True) -> bool:
            self.close_calls += 1
            self.log.append("close_session")
            raise LcedaCliError("close_session failed")

        def abort_session(self, sid: str) -> bool:
            self.abort_calls += 1
            self.log.append("abort_session")
            raise LcedaCliError("abort_session failed")

        def invoke(self, sid, api, **kw):
            self.log.append(api)
            return SimpleNamespace(value=True)

        def run_detailed_drc(self, sid):
            raise LcedaCliError("baseline DRC crashed")

    client = TeardownFailClient(path)
    adapter = LcedaCliAdapter(client, project_path=path, epcb2_path=path)
    res = adapter.apply_batch_patches_with_prune(batch())
    assert res["status"] == "uncertain"
    assert res["rollback_verified"] is False
    assert res["editor_rollback"] is False
    assert adapter._uncertain is True
    assert adapter.session_id is None
    assert client.close_calls == 1
    assert client.abort_calls == 1
    with pytest.raises(LcedaValidationError, match="Reconcile"):
        adapter.apply_batch_patches_with_prune(batch())


def test_batch_prune_pre_dispatch_baseline_drc_failure_stays_rolled_back(tmp_path: Path) -> None:
    path = tmp_path / "pre_dispatch_fail.epcb2"
    path.write_bytes(b"original")

    class BaselineFailClient(MockClient):
        def run_detailed_drc(self, sid):
            raise LcedaCliError("Incomplete DRC")

    client = BaselineFailClient(path, 0, 0)
    adapter = LcedaCliAdapter(client, epcb2_path=path, session_id="live-pre")
    res = adapter.apply_batch_patches_with_prune(batch())
    assert res["status"] == "rolled_back"
    assert res["rollback_verified"] is True
    assert res["editor_rollback"] is True
    assert adapter._uncertain is False
    assert "patch:stitch_batch" not in client.log
    assert LCEDA_API_METHODS["doc_undo_last_command_group"] not in client.log
    assert path.read_bytes() == b"original"