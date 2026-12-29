from types import SimpleNamespace

import pytest

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter,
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


def test_patch_invoke_script_sets_expected_via_types():
    _code, args = _build_patch_invoke_script(batch()[0])
    assert _build_patch_invoke_script(batch()[1])[1]["viaType"] == 2
    assert args["viaType"] == 0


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
