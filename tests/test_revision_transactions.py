"""End-to-end hardware transaction tests. Only temporary repositories are written."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.vcs import savepoint as transactions
from eprjphys.vcs.lifecycle import POLICY_FILE, load_policy
from eprjphys.vcs.store import HardwareRepo


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "private"))
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    board = tmp_path / "board.epro2"
    shutil.copyfile(Path(__file__).parent / "fixtures/public/mini_2layer.epro2", board)
    client = McpSyncTestClient()

    def rpc(tool, **fields):
        return client.call_dict("eprjphys_" + tool, dict(repo_root=str(tmp_path), **fields))

    assert rpc("vcs_init")["created"]
    assert not rpc("vcs_init")["created"]
    return board, HardwareRepo(tmp_path), rpc


def modify(board, title=b"board_revision_B"):
    with zipfile.ZipFile(board) as z:
        name = z.namelist()[0]
        payload = z.read(name)
    with zipfile.ZipFile(board, "w") as z:
        z.writestr(name, payload.replace(b"mini_2layer_demo", title))


def fake_gate(monkeypatch, outcomes):
    calls = []

    def gate(board, **fields):
        calls.append(fields)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return dict(
            report_id="report-" + str(len(calls)),
            exit_code=outcome,
            signoff={"level": "fail" if outcome else "pass"},
            status="failed" if outcome else "passed",
            source_integrity_verified=True,
        )

    monkeypatch.setattr(transactions, "run_ci_pipeline", gate)
    monkeypatch.setattr(transactions, "read_gate", lambda *args: {})
    return calls


@pytest.mark.integration
def test_mcp_history_management(project, monkeypatch, tmp_path):
    board, repo, rpc = project
    original = board.read_bytes()
    fake_gate(monkeypatch, [0])
    a = rpc("vcs_commit", board_path=str(board), message="first")["commit_id"]
    assert rpc("vcs_branch", action="create", name="experiment")["commit_id"] == a
    assert rpc("vcs_branch", action="switch", name="experiment")["branch"] == "experiment"
    assert rpc("vcs_branch", action="switch", name="main")["branch"] == "main"
    assert rpc("vcs_branch", action="delete", name="experiment")["deleted"]
    assert len(rpc("vcs_branch")["branches"]) == 1
    assert rpc("vcs_tag", action="create", name="v1")["commit_id"] == a
    assert rpc("vcs_tag")["tags"][0]["name"] == "v1"
    modify(board)
    b = rpc("vcs_commit", board_path=str(board), message="second")["commit_id"]
    out = rpc("vcs_checkout", ref="v1", output_path="export.epro2")
    assert out["verified"] and (tmp_path / "export.epro2").read_bytes() == original, out
    assert not rpc("vcs_checkout", ref="v1", output_path="board.epro2")["ok"]
    assert not rpc("vcs_checkout", ref="v1", output_path="../outside.epro2")["ok"]
    assert not rpc("vcs_revert", ref=a, board_path=str(board), expected_head=a)["ok"]
    result = rpc("vcs_revert", ref="v1", board_path=str(board), expected_head=b)
    assert result["ok"] and result["revalidation"]["passed"], result
    assert result["commit_id"] not in (a, b)
    assert board.read_bytes() == original
    assert [c["commit_id"] for c in repo.log()] == [result["commit_id"], b, a]


@pytest.mark.integration
@pytest.mark.parametrize("failure", [1, RuntimeError("interrupted CI")])
def test_exactly_one_rollback_with_fresh_gates(project, monkeypatch, failure):
    board, repo, rpc = project
    original = board.read_bytes()
    args = dict(board_path=str(board), message="change")
    calls = fake_gate(monkeypatch, [0, failure, 0])
    a = rpc("workbench_transaction", expected_head="unborn", **args)
    assert a["ok"], a
    modify(board)
    (board.parent / "power-intent.yaml").write_text("{}\n")
    result = rpc("workbench_transaction", expected_head=a["commit_id"], **args)
    assert not result["ok"] and result["transaction_state"] == "rolled_back", result
    assert result["failed_commit_id"] == repo.log()[1]["commit_id"]
    assert result["rollback"]["revalidation"]["report_id"] == "report-3"
    assert result["head_commit_id"] == calls[-1]["commit_id"]
    assert calls[-1]["host_drc"] is None and calls[-1]["base_ref"] == result["commit_id"]
    assert board.read_bytes() == original
    assert not (board.parent / "power-intent.yaml").exists()
    assert len(repo.log()) == 3 and not repo.list_locks()
    event_path = repo.config_file.parent / "transactions" / (result["transaction_id"] + ".json")
    assert json.loads(event_path.read_bytes())["state"] == "rolled_back"
    assert not rpc("workbench_transaction", expected_head=a["commit_id"], **args)["ok"]
    assert len(repo.log()) == 3


@pytest.mark.integration
def test_incomplete_quick_signoff_does_not_revert_a_passing_commit(project, monkeypatch):
    board, repo, rpc = project
    parent = repo.commit(board, "baseline")
    modify(board)
    changed = board.read_bytes()
    monkeypatch.setattr(transactions, "read_gate", lambda *args: {})
    monkeypatch.setattr(
        transactions, "run_ci_pipeline",
        lambda *args, **kwargs: dict(
            report_id="incomplete", status="pass", exit_code=0,
            source_integrity_verified=True,
            signoff=dict(level="fail", required_skipped=["S6:netcheck"], blocking_count=0),
        ),
    )
    result = rpc(
        "workbench_transaction", expected_head=parent["commit_id"], board_path=str(board),
        message="edit PCB", target="pr-fast",
    )
    assert result["ok"] and not result["passed"]
    assert result["rollback"]["skipped"] == "signoff_incomplete"
    assert repo.resolve_ref("HEAD") == result["commit_id"]
    assert len(repo.log()) == 2 and board.read_bytes() == changed


@pytest.mark.integration
def test_failed_revalidation_never_recurses(project, monkeypatch):
    board, repo, rpc = project
    fake_gate(monkeypatch, [1, 1])
    a = repo.commit(board, "baseline")
    modify(board)
    result = rpc(
        "workbench_transaction", expected_head=a["commit_id"], board_path=str(board), message="try"
    )
    assert not result["ok"] and not result["rollback"]["ok"], result
    assert result["rollback"]["error_code"] == "REVALIDATION_FAILED"
    assert len(repo.log()) == 3


@pytest.mark.integration
def test_ci_concurrent_user_edit_is_preserved(project, monkeypatch):
    board, repo, rpc = project
    a = repo.commit(board, "baseline")
    modify(board)

    def concurrent_edit(path, **kwargs):
        with path.open("ab") as out:
            out.write(b"user changed this")
        raise RuntimeError("CI interrupted")

    monkeypatch.setattr(transactions, "run_ci_pipeline", concurrent_edit)
    result = rpc(
        "workbench_transaction",
        expected_head=a["commit_id"],
        board_path=str(board),
        message="before interruption",
    )
    assert not result["ok"] and "STALE_BOARD" in result["error"], result
    assert board.read_bytes().endswith(b"user changed this")
    assert len(repo.log()) == 2 and not repo.list_locks()


@pytest.mark.parametrize(
    "policy",
    [
        "version: 2",
        "version: true",
        "version: 1\nrollback: yes",
        "version: 1\nrevalidate: 'no'",
        "on_ci_failure: keep",
    ],
)
def test_unknown_policy_rejected(tmp_path, policy):
    (tmp_path / POLICY_FILE).write_text(policy)
    with pytest.raises(ValueError):
        load_policy(tmp_path)


def test_editor_fence_survives_stale_autosave(tmp_path, monkeypatch):
    from eprjphys.server import http_bridge as bridge
    from eprjphys.vcs.archive import read_board_bytes
    from eprjphys.vcs.lifecycle import fence_path

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(bridge, "_managed_workspaces_root", lambda: tmp_path / "managed")
    fake_gate(monkeypatch, [0])
    source = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    original = source.read_bytes()

    def upload(data):
        return bridge._sync_managed_workspace(
            data, "board.epro2", project_uuid="P", document_uuid="D", project_name="test"
        )

    first = upload(original)
    repo = HardwareRepo(first["repo_root"])
    board = Path(first["board_path"])
    a = repo.resolve_ref("HEAD")
    edited = tmp_path / "edited.epro2"
    shutil.copyfile(source, edited)
    modify(edited)
    assert upload(edited.read_bytes())["managed"]
    b = repo.commit(board, "second")["commit_id"]
    result = transactions.savepoint(
        dict(action="revert", ref=a, expected_head=b, board_path=board, repo_root=repo.root_dir)
    )
    assert result["error_code"] == "EDITOR_SYNC_PENDING", result
    assert fence_path(repo).exists()
    assert "EDITOR_SYNC_PENDING" in upload(edited.read_bytes())["workspace_error_detail"]
    assert read_board_bytes(board) == original and board.read_bytes() != original
    assert upload(original)["managed"]
    assert not fence_path(repo).exists()


@pytest.mark.integration
def test_restore_from_plain_commit_runs_real_ci(project):
    board, repo, rpc = project
    yaml = board.parent / "power-intent.yaml"
    yaml.write_bytes(b"{}\n")
    a = repo.commit(board, "baseline")
    modify(board)
    yaml.write_bytes(b"ambient_temp_c: 31\n")
    b = repo.commit(board, "candidate")
    result = rpc(
        "vcs_revert", ref=a["commit_id"], board_path=str(board), expected_head=b["commit_id"]
    )
    assert result["revalidation"]["report_id"], result
    assert result["revalidation"]["source_integrity_verified"], result
    assert yaml.read_bytes() == b"{}\n"
    assert repo.get_commit()["parent_ids"] == [b["commit_id"]]
    assert (
        repo.read_ledger(commit_id=result["commit_id"])[-1]["report_id"]
        == result["revalidation"]["report_id"]
    )


@pytest.mark.integration
def test_keep_policy_and_clean_rollback_requirement(project, monkeypatch):
    board, repo, rpc = project
    (board.parent / POLICY_FILE).write_text("version: 1\non_ci_failure: keep\n")
    fake_gate(monkeypatch, [1])
    a = repo.commit(board, "stable")
    modify(board)
    result = rpc(
        "workbench_transaction",
        board_path=str(board),
        expected_head=a["commit_id"],
        message="keep despite failed CI",
    )
    assert result["rollback"]["skipped"] == "policy_keep" and not result["passed"]
    assert len(repo.log()) == 2
    with board.open("ab") as stream:
        stream.write(b"uncommitted")
    result = rpc(
        "vcs_revert", board_path=str(board), expected_head=result["commit_id"], ref=a["commit_id"]
    )
    assert not result["ok"] and board.read_bytes().endswith(b"uncommitted")
    assert len(repo.log()) == 2


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for host simulation")
def test_panel_restore_checks_document_source_save_and_export():
    source = (
        Path(__file__).parents[1] / "jlc-extension/iframe/src/js/workbench_bridge.js"
    ).read_text(encoding="utf-8")
    harness = r"""
    const assert = require('node:assert/strict');
    const state = {loadedDocumentUuid:'doc',loadedBoardIdentity:{projectUuid:'p'},boardToken:'B'};
    let live='B', uuid='doc', writes=0, saves=0, exports=0, saveOK=true;
    const readEdaProjectContext=async()=>({documentUuid:uuid,projectUuid:'p',hasOpenPcb:true});
    const verifyCanvasBeforeWrite=async()=>{};
    const markCanvasDirty=()=>{state.boardDirty=true};
    const handleReadCurrentPcb=async()=>{
      exports++; state.boardToken=live; state.boardDirty=false;
      return {board_token:live};
    };
    const eda={sys_FileManager:{
      getDocumentSource:async()=>live,
      setDocumentSource:async s=>{writes++;live=s;return true}
    },pcb_Document:{save:async()=>{saves++;return saveOK}}};
    const cmd={action:'restore',board_token:'B',expected_source:'B',restore_source:'A',
               document_uuid:'doc',project_uuid:'p'};
    (async()=>{
      const snap = await WorkbenchBridge.execute({...cmd,action:'mirror'});
      assert.equal(snap.document_source,'B');
      uuid='other';
      assert.equal((await WorkbenchBridge.execute(cmd)).ok,false);
      uuid='doc'; live='user edits';
      assert.equal((await WorkbenchBridge.execute(cmd)).ok,false);
      assert.equal(writes,0);
      live='B'; saveOK=false;
      assert.equal((await WorkbenchBridge.execute(cmd)).ok,false);
      assert.equal(state.boardDirty,true);
      assert.equal(exports,1);
      saveOK=true;
      const retry=await WorkbenchBridge.execute(cmd, true);
      assert.equal(retry.ok,true,retry.error);
      assert.equal(writes,1);
      live='B'; state.boardToken='B'; state.boardDirty=false;
      const result=await WorkbenchBridge.execute(cmd);
      assert.equal(result.ok,true,result.error);
      assert.equal(result.source_verified,true);
      assert.equal(result.board_token,'A');
      assert.equal(saves,3);
      assert.equal(exports,3);
      assert.equal(state.txRunning,false);
      assert.equal((await WorkbenchBridge.execute(cmd)).ok,false);
      assert.equal(writes,2);
    })().catch(err=>{console.error(err);process.exitCode=1});
    """
    subprocess.run(["node", "-"], input=source + harness, text=True, encoding="utf8", check=True)


def test_managed_editor_restore_and_reexport(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from eprjphys.server import http_bridge as bridge
    from eprjphys.services import workbench_service as service
    from eprjphys.services.vcs_service import run_vcs_status
    from eprjphys.vcs.lifecycle import capture_source, fence_path

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(bridge, "_managed_workspaces_root", lambda: tmp_path / "managed")
    fake_gate(monkeypatch, [0])
    sample = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"

    def upload(data):
        return bridge._sync_managed_workspace(
            data, "board.epro2", project_uuid="P", document_uuid="D", project_name="test"
        )

    first = upload(sample.read_bytes())
    repo = HardwareRepo(first["repo_root"])
    board = Path(first["board_path"])
    a = repo.resolve_ref("HEAD")
    capture_source(repo, board, "source A")
    edited = tmp_path / "edited.epro2"
    shutil.copyfile(sample, edited)
    modify(edited)
    upload(edited.read_bytes())
    capture_source(repo, board, "source B")
    b = repo.commit(board, "new version")["commit_id"]
    entry = SimpleNamespace(
        managed_board_path=str(board), board_token="token", project_uuid="P", document_uuid="D"
    )
    panel = dict(client_id="panel", board_token="token", project_uuid="P", document_uuid="D")
    gateway = SimpleNamespace(
        board_cache=SimpleNamespace(workbench_entries=lambda: [entry]),
        panel_mailbox=SimpleNamespace(peers=lambda mgr: [panel]),
        lease_manager=object(),
    )
    monkeypatch.setattr(service, "_resolve_active_bridge", lambda runtime: gateway)
    monkeypatch.setattr(service, "mint_runtime_board_ref", lambda *a, **kw: "c_fresh")
    writes = []

    def restore(runtime, action, **kw):
        assert action == "restore" and kw["target_document_uuid"] == "D"
        txid = json.loads(fence_path(repo).read_bytes())["transaction_id"]
        assert kw["extra_args"].pop("transaction_id") == txid
        assert kw["extra_args"] == dict(
            board_token="token", expected_source="source B", restore_source="source A"
        )
        assert run_vcs_status(repo_root=repo.root_dir)["editor_sync"] == "pending"
        with pytest.raises(Exception, match="pending editor"):
            repo.commit(board, "must be blocked")
        writes.append(action)
        assert upload(sample.read_bytes())["managed"]
        return dict(ok=True, source_verified=True)

    monkeypatch.setattr(service, "_ask_live_panel", restore)
    out = service.run_workbench_savepoint(
        None,
        action="revert",
        ref=a,
        expected_head=b,
        board_path=str(board),
        repo_root=str(repo.root_dir),
        message="restore",
    )
    assert out["ok"] and out["editor_sync"] == "verified", out
    assert writes == ["restore"] and not fence_path(repo).exists()
    assert out["revalidation"]["passed"] and out["board_ref"] == "c_fresh"


@pytest.mark.integration
def test_cli_transaction_and_revert_use_registered_schema(project, monkeypatch, capsys):
    from eprjphys.cli.main import main

    board, repo, _ = project
    a = repo.commit(board, "baseline")["commit_id"]
    modify(board)
    fake_gate(monkeypatch, [0, 0])
    common = ["--engine", "local", "--board-path", str(board), "--repo-root", str(repo.root_dir)]
    capsys.readouterr()
    assert (
        main(["workbench", "transaction", *common, "--message", "change", "--expected-head", a])
        == 0
    )
    b = json.loads(capsys.readouterr().out)["commit_id"]
    assert main(["vcs", "revert", *common, "--ref", a, "--expected-head", b]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["revalidation"]["passed"] and data["reverts"] == b
    assert len(repo.log()) == 3


@pytest.mark.integration
def test_status_fast_path_skips_reparse_when_clean(project, monkeypatch):
    from eprjphys.vcs import store as store_mod

    board, repo, _ = project
    repo.commit(board, "baseline")

    called = []
    orig = store_mod.extract_board_snapshot

    def spy(path):
        called.append(path)
        return orig(path)

    monkeypatch.setattr(store_mod, "extract_board_snapshot", spy)
    st = repo.status(board)
    assert st["state"] == "clean" and not st["raw_changed"] and not st["canonical_changed"]
    assert called == []

    modify(board)
    st2 = repo.status(board)
    assert st2["state"] == "modified" and st2["raw_changed"]
    assert len(called) == 1


def test_guard_upload_accepts_canonical_equivalent_post_restore(tmp_path, monkeypatch):
    from eprjphys.server import http_bridge as bridge
    from eprjphys.vcs.lifecycle import fence_path, guard_upload

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(bridge, "_managed_workspaces_root", lambda: tmp_path / "managed")
    fake_gate(monkeypatch, [0])
    source = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    original = source.read_bytes()

    def upload(data):
        return bridge._sync_managed_workspace(
            data, "board.epro2", project_uuid="P2", document_uuid="D2", project_name="canon-test"
        )

    first = upload(original)
    repo = HardwareRepo(first["repo_root"])
    board = Path(first["board_path"])
    a = repo.resolve_ref("HEAD")

    edited = tmp_path / "edited.epro2"
    shutil.copyfile(source, edited)
    modify(edited)
    assert upload(edited.read_bytes())["managed"]
    b = repo.commit(board, "second")["commit_id"]

    result = transactions.savepoint(
        dict(action="revert", ref=a, expected_head=b, board_path=board, repo_root=repo.root_dir)
    )
    assert result["error_code"] == "EDITOR_SYNC_PENDING"
    assert fence_path(repo).exists()

    # Re-pack original with an extra non-PCB metadata file so raw digest differs,
    # while canonical PCB snapshot is identical to target A.
    repacked = tmp_path / "repacked_a.epro2"
    with zipfile.ZipFile(source, "r") as zin, zipfile.ZipFile(repacked, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("meta_extra.txt", b"export-nonce-12345")

    assert guard_upload(repo, board, repacked.read_bytes(), bridge._canonical_upload_digest) is True
    with pytest.raises(ValueError, match="EDITOR_SYNC_PENDING"):
        guard_upload(repo, board, edited.read_bytes(), bridge._canonical_upload_digest)

