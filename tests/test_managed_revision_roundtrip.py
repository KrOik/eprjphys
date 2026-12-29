"""Round trips through the same encrypted workspace used by the EDA panel."""

import base64
import hashlib
import io
import json
import os
import zipfile
from functools import cache
from pathlib import Path

import pytest

from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    is_sealed_bytes,
    seal_bytes,
    vault_key_scope,
)
from eprjphys.mcp.project_cache import _source_stamp
from eprjphys.server import http_bridge as bridge
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.store import HardwareRepo, VcsError
from test_vcs_bridge import (
    KICAD_BASE_BOARD,
    KICAD_HEAD_BOARD,
    _make_epro2_bytes,
    _post_json,
    _running_bridge,
)


@pytest.fixture(autouse=True)
def local_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "key"))


def test_ciphertext_churn_does_not_change_source_stamp(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    key = bytes(range(32))

    def write(data):
        board.write_bytes(seal_bytes(key, data, aad=board.name.encode(), context=b"managed-board"))
        os.utime(board, (10, 10))

    with vault_key_scope(key):
        write(b"version A")
        first = _source_stamp(board)
        write(b"version A")
        assert _source_stamp(board) == first
        write(b"version B")
        assert _source_stamp(board) != first
        board.write_bytes(board.read_bytes()[:-1])
        with pytest.raises(VaultDecryptionError):
            _source_stamp(board)


def test_first_deferred_upload_survives_next_export_and_rename():
    def upload(raw, name):
        return bridge._sync_managed_workspace(
            raw.encode(), name, document_uuid="doc", project_uuid="p", defer_baseline_commit=True
        )

    first = upload(KICAD_BASE_BOARD, "a.kicad_pcb")
    second = upload(KICAD_HEAD_BOARD, "renamed.kicad_pcb")
    assert first["board_path"] == second["board_path"]
    repo = HardwareRepo(first["repo_root"])
    assert repo.get_blob(repo.get_commit()["raw_blob"]) == KICAD_BASE_BOARD.encode()
    assert read_board_bytes(Path(second["board_path"])) == KICAD_HEAD_BOARD.encode()


@pytest.mark.parametrize("suffix", [".epcb2", ".epru", ".kicad_pcb"])
def test_encrypted_standalone_board_reopen_and_cache(tmp_path, suffix):
    from eprjphys.mcp.project_cache import read_project
    from eprjphys.pipeline import BoardGeometryCache

    fixtures = Path(__file__).parent / "fixtures/public"
    if suffix == ".epcb2":
        raw = (fixtures / "mini_4layer.eprj3/PCB/board.epcb2").read_bytes()
    elif suffix == ".epru":
        with zipfile.ZipFile(fixtures / "mini_2layer.epro2") as z:
            raw = z.read(z.namelist()[0])
    else:
        raw = KICAD_BASE_BOARD.encode()
    path = tmp_path / ("pcb" + suffix)
    loader = BoardGeometryCache()
    bridge._write_managed_file(path, raw)
    first = loader.get_or_load(path)
    assert read_project(path).board.name == first.name
    bridge._write_managed_file(path, raw)
    assert loader.get_or_load(path) is first
    stat = path.stat()
    changed = raw.replace(b"mini_", b"demo_").replace(b"VDD_3V3", b"VDD_1V8")
    assert changed != raw and len(changed) == len(raw)
    bridge._write_managed_file(path, changed)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert loader.get_or_load(path) is not first
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(VaultDecryptionError):
        loader.get_or_load(path)


def test_identical_archive_keeps_per_revision_editor_original_and_rejects_stale_token(tmp_path):
    binding = dict(document_uuid="doc", project_uuid="p")
    with _running_bridge(tmp_path) as url:

        def post(route, **kwargs):
            status, _, data = _post_json(url, "/api/v1/" + route, kwargs)
            assert status == 200, data
            return data

        def inspect(raw, source, **kwargs):
            return post(
                "inspect",
                **binding,
                filename="a.kicad_pcb",
                editor_source=source,
                content_base64=base64.b64encode(raw.encode()).decode(),
                **kwargs,
            )

        first = inspect(KICAD_BASE_BOARD, "original source")
        ws = first["workspace"]
        args = dict(repo_root=ws["repo_root"], board_path=ws["board_path"])
        repo = HardwareRepo(ws["repo_root"])
        a = repo.get_commit()
        inspect(KICAD_BASE_BOARD, "second source")
        b = post("vcs/commit", **args, message="second")["commit"]
        latest = inspect(KICAD_HEAD_BOARD, "latest source")
        code, _, _ = _post_json(
            url, "/api/v1/vcs/commit", dict(args, board_token=first["board_token"], message="stale")
        )
        assert code >= 400 and repo.resolve_ref("HEAD") == b["commit_id"]
        c = post("vcs/commit", **args, message="latest")["commit"]
        for version, text in [(a, "original source"), (b, "second source")]:
            assert repo.get_blob(version["editor_source_blob"]).decode() == text
            assert is_sealed_bytes(repo._object_path(version["editor_source_blob"]).read_bytes())
        restored = post(
            "vcs/revision",
            **args,
            **binding,
            board_token=latest["board_token"],
            action="restore",
            branch="main",
            confirmed=True,
            ref=a["commit_id"],
            expected_head=c["commit_id"],
            expected_source=c["source_sha256"],
        )
        editor = restored["editor"]
        assert editor["restore_source"] == "original source"
        assert repo.get_commit()["editor_source_blob"] == a["editor_source_blob"]
        resync = inspect(
            KICAD_BASE_BOARD + "\n; save time",
            "reserialized",
            restore_transaction_id=editor["transaction_id"],
        )
        assert resync["workspace"]["fence_cleared"]
        assert read_board_bytes(Path(ws["board_path"])) == KICAD_BASE_BOARD.encode()
        again = post(
            "vcs/revision",
            **args,
            **binding,
            board_token=resync["board_token"],
            action="restore",
            branch="main",
            confirmed=True,
            ref=b["commit_id"],
            expected_head=restored["commit_id"],
            expected_source=a["source_sha256"],
        )
        assert again["editor"]["restore_source"] == "second source"
        assert again["editor"]["expected_source"] == "reserialized"
        post("cache/clear", clear_boards=True, clear_workspaces=True)
        assert repo.is_initialized()
        assert repo.get_blob(a["raw_blob"]) == KICAD_BASE_BOARD.encode()


def test_corrupt_work_file_and_history_are_not_overwritten():
    raw = KICAD_BASE_BOARD.encode()
    ws = bridge._sync_managed_workspace(raw, "a.kicad_pcb")
    board = Path(ws["board_path"])
    repo = HardwareRepo(board.parent)
    broken = b"BAD!" + board.read_bytes()[4:]
    board.write_bytes(broken)
    failed = bridge._sync_managed_workspace(raw, board.name)
    assert failed["workspace_error"] and failed["history_workspace"]["history_only"]
    assert failed["history_workspace"]["repo_root"] == ws["repo_root"]
    assert board.read_bytes() == broken
    with pytest.raises(VcsError):
        repo.checkout("HEAD", repo.head_file)
    blob = repo._object_path(repo.get_commit()["raw_blob"])
    blob.write_bytes(blob.read_bytes()[:-1])
    with pytest.raises(VcsError):
        repo.put_blob(raw)


def test_native_reexport_before_and_after_restore_with_receipt(tmp_path):
    archive = cache(_make_epro2_bytes)
    sample = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(sample) as project:
        a = project.read(project.namelist()[0])
    b = a.replace(b"mini_2layer_demo", b"edited_title")

    def reexport(text):
        return text.replace(b'"ticket":10', b'"ticket":10001,"timestamp":567') + (
            b'\n{"type":"CANVAS","ticket":20000}||{"zoom":1.5}|\n'
        )

    binding = dict(project_uuid="p", document_uuid="pcb_mini2")
    with _running_bridge(tmp_path) as url:

        def post(route, **args):
            status, _, data = _post_json(url, "/api/v1/" + route, args)
            assert status == 200, data
            return data

        def inspect(text, txid=None):
            raw = archive(text)
            return post(
                "inspect",
                **binding,
                filename="PCB.epro2",
                restore_transaction_id=txid,
                content_base64=base64.b64encode(raw).decode(),
            )

        ws = inspect(a)["workspace"]
        repo = HardwareRepo(ws["repo_root"])
        first = repo.get_commit()
        args = dict(repo_root=ws["repo_root"], board_path=ws["board_path"])
        inspect(b)
        second = post("vcs/commit", **args, message="changed title")["commit"]
        live = inspect(reexport(b))
        status = post("vcs/status", **args)
        result = post(
            "vcs/revision",
            **args,
            **binding,
            ref=first["commit_id"],
            branch="main",
            expected_head=second["commit_id"],
            confirmed=True,
            action="restore",
            board_token=live["board_token"],
            expected_source=status["board_status"]["source_sha256"],
        )
        assert repo.get_blob(repo.get_commit(result["backup_id"])["raw_blob"]) == archive(
            reexport(b)
        )
        txid = result["editor"]["transaction_id"]
        assert inspect(reexport(a), "wrong").get("workspace_error")
        assert inspect(reexport(b), txid).get("workspace_error")
        # Same geometry but different text must not pass through a permissive geometry check.
        assert inspect(reexport(a.replace(b"mini_2layer_demo", b"other_title")), txid).get(
            "workspace_error"
        )
        assert post("vcs/status", **args)["editor_pending"]
        for _ in range(2):
            assert inspect(reexport(a), txid)["workspace"]["fence_cleared"]
            assert read_board_bytes(Path(ws["board_path"])) == archive(a)
        assert not post("vcs/status", **args)["editor_pending"]
        assert repo.resolve_ref("HEAD") == result["commit_id"]
        # A routine read after the successful restore no longer sends a transaction ID.
        # The verified serialization should still keep this HEAD clean.
        assert not inspect(reexport(a)).get("workspace_error")
        assert post("vcs/status", **args)["board_status"]["state"] == "clean"
        assert read_board_bytes(Path(ws["board_path"])) == archive(a)
        inspect(b)
        assert inspect(reexport(a), txid).get("workspace_error")
        assert read_board_bytes(Path(ws["board_path"])) == archive(b)


def test_editor_build_and_active_layer_change_after_restoring_older_export():
    """A 4.1.126 save may reproduce the exact pre-restore ZIP for a 4.1.128 target."""
    from eprjphys.vcs.lifecycle import extract_pcb_document_source, fence_path

    sample = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(sample) as project:
        original = project.read(project.namelist()[0])

    def export(text, preview, artwork=b"logo"):
        buf = io.BytesIO(_make_epro2_bytes(text))
        with zipfile.ZipFile(buf, "a") as z:
            z.writestr("IMAGE/pcb_mini2.webp", preview)
            z.writestr("IMAGE/other.webp", artwork)
        return buf.getvalue()

    target = export(original.replace(b"4.1.126", b"4.1.128"), b"before")
    current = export(original, b"after")
    src = extract_pcb_document_source(target) + '\n{"type":"ACTIVE_LAYER"}||{"layerId":16}|'
    live = extract_pcb_document_source(current) + '\n{"type":"ACTIVE_LAYER"}||{"layerId":2}|'

    def upload(raw, source, tx=None):
        return bridge._sync_managed_workspace(
            raw,
            "PCB.epro2",
            project_uuid="p",
            document_uuid="pcb_mini2",
            editor_text=source,
            restore_transaction_id=tx,
        )

    ws = upload(target, src)
    repo = HardwareRepo(ws["repo_root"])
    board = Path(ws["board_path"])
    head = repo.get_commit()
    # Pending transaction created by a build which treated the two exports as different.
    fence_path(repo).write_text(
        json.dumps(
            dict(
                board=board.name,
                transaction_id="restore",
                from_sha=hashlib.sha256(current).hexdigest(),
                to_sha=head["source_sha256"],
                from_editor_blob=repo.put_blob(live.encode()),
                to_editor_blob=head["editor_source_blob"],
            )
        ),
        encoding="utf8",
    )
    assert upload(current, live).get("workspace_error")
    assert upload(current, live, "wrong").get("workspace_error")
    assert upload(current, live.replace('"type":"LINE"', '"type":"VIA"', 1), "restore").get(
        "workspace_error"
    )
    assert fence_path(repo).exists()
    assert upload(current, live, "restore")["fence_cleared"]
    assert not fence_path(repo).exists()
    assert upload(current, live)["source_sha256"] == head["source_sha256"]
    assert read_board_bytes(board) == target
    assert len(repo.log()) == 1
    assert bridge._canonical_upload_digest(target) != bridge._canonical_upload_digest(current)
    for changed in (
        export(original, b"after", b"edited logo"),
        export(original.replace(b"mini_2layer_demo", b"other_title"), b"after"),
    ):
        assert bridge._canonical_upload_digest(changed, vcs_document_uuid="pcb_mini2") != (
            bridge._canonical_upload_digest(target, vcs_document_uuid="pcb_mini2")
        )


def test_native_export_matches_pinned_rules_and_rebuilt_copper():
    from eprjphys.vcs.lifecycle import (
        _engineering_fingerprint,
        _verified_native_export,
        same_pcb_source,
    )

    header = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb-1"}|'
    rule = '{"type":"RULE_SELECTOR","id":"r1"}||{"ruleKeyValue":{"SAFE":"clearance1"}}|'
    copper = (
        '{"type":"POURED","id":"c1"}||{"pourFill":[{"path":[[1,2,3]],"id":"1234567812345678"}]}'
    )
    rebuilt = copper.replace("1234567812345678", "0123456789abcdef").replace(
        "[1,2,3]", "[1,2.0000000001,3]"
    )
    original = "\n".join([header, rule, copper])
    live = "\n".join([header, rebuilt + "|", rule])
    saved = live + '\n{"type":"RULE_SELECTOR","id":"r2","firstTicket":42}|||'
    assert same_pcb_source(original, live)
    assert not same_pcb_source(original, live.replace("clearance1", "other"))
    assert not same_pcb_source(original, live.replace("[1,2.", "[4,2."))
    assert _verified_native_export(original, saved, live)
    assert not _verified_native_export(original, saved.replace("clearance1", "other"), live)
    assert not _verified_native_export(original, saved.replace("[1,2.", "[4,2."), live)
    assert not _verified_native_export(original, saved + "\n" + rule, live)

    def fingerprint(points, net="GND"):
        row = dict(points=points, net=net, layer="Bottom")
        return _engineering_fingerprint(dict(geometry=dict(pours=[row])))

    ring = [[0, 0], [1, 0], [1, 2], [0, 2]]
    assert fingerprint(ring) == fingerprint(ring[::-1]) == fingerprint(ring[2:] + ring[:2])
    assert fingerprint(ring) != fingerprint([*ring[:-1], [0, 3]])
    assert fingerprint(ring) != fingerprint(ring, "VCC")


def test_rebuilt_pour_dedup_requires_confirmation_and_identical_copper():
    from eprjphys.vcs.lifecycle import _engineering_fingerprint

    ring = [[0, 0], [1, 0], [1, 2], [0, 2]]
    region = dict(id="r", points=ring, net="GND", layer="Bottom")
    fill = dict(region, id="f", points=ring[2:] + ring[:2])

    def fingerprint(*rows, confirmed=False):
        snapshot = dict(board_meta=dict(pour_count=len(rows)), geometry=dict(pours=list(rows)))
        return _engineering_fingerprint(snapshot, confirmed_rebuild=confirmed)

    target = fingerprint(region)
    assert fingerprint(region, fill) != target
    assert fingerprint(region, fill, confirmed=True) == target
    for change in (
        dict(net="VCC"),
        dict(layer="Top"),
        dict(holes=[ring]),
        dict(points=[*ring[:-1], [0, 2.001]]),
    ):
        assert fingerprint(region, fill | change, confirmed=True) != target


def test_confirmed_copper_rebuild_survives_refresh_without_dirty_snapshot(tmp_path):
    from eprjphys.vcs.lifecycle import (
        editor_source_changed,
        extract_pcb_document_source,
        fence_path,
        read_fence,
        rebuilt_copper_summary,
        same_pcb_source,
    )

    sample = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(sample) as z:
        raw = z.read(z.namelist()[0])
    original = raw.replace(b'"strokeWidth":0', b'"id":"e2530","strokeWidth":0')
    rebuilt = original.replace(b'"e2530"', b'"0123456789abcdef"').replace(
        b'0,0,"L",100,0,100,100,0,100,0,0', b'100,0,"L",100,100.001,0,100,0,0,100,0'
    )
    target = extract_pcb_document_source(_make_epro2_bytes(original))
    live = extract_pcb_document_source(_make_epro2_bytes(rebuilt))
    assert not same_pcb_source(target, live)
    for change in (
        live.replace("100.001", "101"),
        live.replace("100.001", "100.1"),
        live.replace('"strokeWidth":0', '"strokeWidth":1'),
        live.replace('"L",100', '"X",100'),
        live.replace("GND", "VCC"),
        live.replace("pcb_mini2", "other"),
        live.replace("POURED", "REMOVED"),
    ):
        assert not rebuilt_copper_summary(target, change)
    binding = dict(project_uuid="project", document_uuid="pcb_mini2")

    def inspect(data, text, **extra):
        code, _, payload = _post_json(
            url,
            "/api/v1/inspect",
            dict(
                **binding,
                filename="PCB.epro2",
                editor_source=text,
                content_base64=base64.b64encode(_make_epro2_bytes(data)).decode(),
                **extra,
            ),
        )
        assert code == 200, payload
        return payload

    with _running_bridge(tmp_path) as url:
        ws = inspect(original, target)["workspace"]
        repo = HardwareRepo(ws["repo_root"])
        head = repo.get_commit()
        fence_path(repo).write_text(
            json.dumps(
                dict(
                    board="PCB.epro2",
                    transaction_id="tx",
                    from_sha="0" * 64,
                    to_sha=head["source_sha256"],
                    to_editor_blob=head["editor_source_blob"],
                )
            ),
            encoding="utf8",
        )
        req = dict(
            **binding,
            action="preview_copper",
            repo_root=ws["repo_root"],
            board_path=ws["board_path"],
            branch="main",
            ref=head["commit_id"],
            expected_head=head["commit_id"],
            restore_transaction_id="tx",
            editor_source=live,
        )
        for wrong in (dict(restore_transaction_id="old"), dict(project_uuid="elsewhere")):
            assert _post_json(url, "/api/v1/vcs/revision", req | wrong)[0] >= 400
        status, _, preview = _post_json(url, "/api/v1/vcs/revision", req)
        assert status == 200, preview
        assert preview["copper"]["contours"] == 1 and preview["copper"]["difference_mm2"] > 0
        approved = dict(restore_transaction_id="tx", accepted_copper=preview["copper"]["digest"])
        assert inspect(rebuilt, live, restore_transaction_id="tx")["workspace_error"]
        wrong_digest = approved | dict(accepted_copper="wrong")
        assert inspect(rebuilt, live, **wrong_digest)["workspace_error"]
        assert inspect(original, live, **approved)["workspace_error"]
        assert read_fence(repo)
        verified = inspect(rebuilt, live, **approved)
        assert verified.get("workspace", {}).get("fence_cleared"), verified.get("workspace_error")
        assert not read_fence(repo)
        assert inspect(rebuilt, live)["workspace"]["source_sha256"] == head["source_sha256"]
        assert not editor_source_changed(repo, head, head["source_sha256"])
        assert len(repo.log()) == 1


def test_only_empty_workspaces_can_expire(tmp_path):
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    empty = tmp_path / "managed" / ("empty-0000000000-" + vault_key_fingerprint()[:12])
    HardwareRepo(empty).init(encrypted=True)
    ws = bridge._sync_managed_workspace(
        KICAD_BASE_BOARD.encode(), "a.kicad_pcb", defer_baseline_commit=True
    )
    os.utime(ws["repo_root"], (1, 1))
    os.utime(empty, (1, 1))
    assert bridge._prune_expired_managed_workspaces(60) == 1
    assert not empty.exists()
    assert Path(ws["board_path"]).is_file()


def test_restore_after_repacking_and_restart(tmp_path):
    """A fresh engine must resume an old pending restore without replaying a stale upload."""
    from eprjphys.vcs.lifecycle import fence_path, read_fence, same_pcb_source

    sample = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(sample) as project:
        a = project.read(project.namelist()[0])
    b = a.replace(b"mini_2layer_demo", b"changed_title")
    binding = dict(project_uuid="project", document_uuid="pcb_mini2")

    def source(width, seq):
        header = dict(docType="PCB", uuid="pcb_mini2", client=f"id-{seq}", version=str(seq))
        return (
            '{"type":"DOCHEAD"}||' + json.dumps(header) + "|\n"
            '{"type":"LINE","id":"l"}||{"width":' + str(width) + ',"version":1}|'
        )

    assert same_pcb_source(source(2, 1), source(2, 2))
    assert not same_pcb_source(source(2, 1), source(3, 2))
    assert not same_pcb_source(source(2, 1), source(2, 1).replace("pcb_mini2", "other"))
    assert not same_pcb_source(source(2, 1), source(2, 1).replace('"version":1', '"version":2'))

    def post(route, **args):
        status, _, result = _post_json(url, "/api/v1/" + route, args)
        assert status == 200, result
        return result

    def inspect(raw, width, seq, **extra):
        data = _make_epro2_bytes(raw, update_time=seq, thumb=str(seq).encode())
        return post(
            "inspect",
            **binding,
            filename="pcb.epro2",
            editor_source=source(width, seq),
            content_base64=base64.b64encode(data).decode(),
            **extra,
        )

    with _running_bridge(tmp_path) as url:
        ws = inspect(a, 1, 1)["workspace"]
        repo = HardwareRepo(ws["repo_root"])
        args = dict(repo_root=ws["repo_root"], board_path=ws["board_path"])
        original = repo.get_commit()
        token = inspect(b, 2, 2)["board_token"]
        second = post("vcs/commit", **args, board_token=token, message="route")["commit"]
        fresh = inspect(b, 2, 3)
        assert fresh["board_token"] == token
        assert fresh["workspace"]["source_sha256"] == second["source_sha256"]
        assert post("vcs/status", **args)["board_status"]["state"] == "clean"
        restored = post(
            "vcs/revision",
            **binding,
            **args,
            board_token=token,
            branch="main",
            action="restore",
            confirmed=True,
            ref=original["commit_id"],
            expected_head=second["commit_id"],
            expected_source=second["source_sha256"],
        )
        assert not restored["backup_id"]
        assert restored["editor"]["expected_source"] == source(2, 3)
        assert repo.get_commit()["parent_ids"] == [second["commit_id"]]
        assert not repo.get_commit()["checks"]
        pending = read_fence(repo)
        # Old builds stored neither editor blob in the pending transaction.
        pending.pop("from_editor_blob")
        pending.pop("to_editor_blob")
        fence_path(repo).write_text(json.dumps(pending), encoding="utf8")
        assert inspect(b, 2, 4)["workspace_error"]
        code, _, error = _post_json(
            url, "/api/v1/vcs/commit", dict(args, board_token=token, message="must not commit")
        )
        assert code >= 400 and error["error_code"] == "editor_sync_pending", error

    with _running_bridge(tmp_path) as url:
        req = dict(
            **binding,
            **args,
            board_token=token,
            branch="main",
            action="resume",
            confirmed=True,
            overwrite_confirmed=True,
            force_editor_sync=True,
            ref=restored["commit_id"],
            expected_head=restored["commit_id"],
        )
        for wrong in (
            dict(project_uuid="other"),
            dict(document_uuid="other"),
            dict(overwrite_confirmed=False),
            dict(force_editor_sync=False),
        ):
            assert _post_json(url, "/api/v1/vcs/revision", {**req, **wrong})[0] >= 400
        reply = post("vcs/revision", **req)
        assert reply["editor"]["force"] is True
        assert reply["editor"]["transaction_id"] == pending["transaction_id"]
        assert reply["editor"]["restore_source"] == source(1, 1)
        verified = inspect(a, 1, 5, restore_transaction_id=pending["transaction_id"])
        assert verified["workspace"]["fence_cleared"]
        assert not post("vcs/status", **args)["editor_pending"]
        assert len(repo.log()) == 3
        changed = inspect(b, 3, 6)
        final = post(
            "vcs/commit",
            **args,
            message="after restore",
            expected_source=changed["workspace"]["source_sha256"],
            board_token=changed["board_token"],
        )["commit"]
        assert final["message"] == "after restore"
        assert final["parent_ids"] == [restored["commit_id"]]
        assert not final["checks"]
        post("vcs/tags", repo_root=ws["repo_root"], action="create", ref="HEAD", name="v1.0")
        assert repo.resolve_ref("v1.0") == final["commit_id"]


@pytest.mark.parametrize("legacy", [False, True])
def test_pending_restore_buttons(tmp_path, legacy):
    """Run real panel buttons, confirmation, restore, export and commit against a test engine."""
    from test_inspectable_items_ui import _run_playwright

    with _running_bridge(tmp_path) as url:
        setup = dict(url=url, a=KICAD_BASE_BOARD, b=KICAD_HEAD_BOARD, legacy=legacy)
        _run_playwright(
            "const setup = "
            + json.dumps(setup)
            + ";\n"
            + r"""
const { chromium } = require(process.env.PW_MODULE);
const assert = require('node:assert/strict');
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(7000);
    const errors = [], revisions = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.exposeFunction('request', async (path, body) => {
      const response = await fetch(setup.url + path, {
        method: 'POST', headers: {'content-type':'application/json'}, body: JSON.stringify(body)
      });
      const data = await response.json();
      if (!response.ok) throw Error(JSON.stringify(data));
      if (path.endsWith('/revision')) {
        revisions.push(body);
        // A normal retry must not trust a server force flag. The old engine
        // returns no force flag at all, even for a confirmed forced retry.
        if (body.action === 'resume' && !body.force_editor_sync) data.editor.force = true;
        else if (setup.legacy) delete data.editor.force;
      }
      if (setup.legacy) {
        delete data.pending_fence;
        if (data.workspace) delete data.workspace.fence_cleared;
      }
      return data;
    });
    // Install the adapters inside the factories before their exports are captured.
    const fixture = html
      .replace('function createTransportModule() {', `
        $&
        bridgeRequest = (...args) => window.requestFixture(...args);
        readEdaProjectContext = async () => window.editorContext;
        getValidatedBridgeBase = () => window.engineUrl;
        showErrorBanner = err => window.report.errors.push(err.message);
      `)
      .replace('function createWorkspaceModule() {', `
        $&
        notifyVcsUpdated = () => window.renderVersions();
      `)
      .replace("Router.register('versions', WsVersions);", `
        $&
        window.renderVersions = () => WsVersions.render(window.testPanel, AppStore.get());
      `);
    await page.setContent(fixture.replace('EngineController.init();', `
      window.startTest = async ({url, a, b}) => {
        const report = window.report = {errors:[], writes:0, saves:0};
        let live = 'A';
        window.editorContext = {
          hasOpenPcb: true, documentUuid: 'd', projectUuid: 'p', boardName: 'test',
        };
        window.eda = {
          sys_FileManager: {
            getDocumentSource: async () => live,
            setDocumentSource: async source => { report.writes++; live = source; return true; },
            getDocumentFile: async () => new File([live === 'A' ? a : b], 'test.kicad_pcb'),
          },
          pcb_Document: {save: async () => {report.saves++; return true;}},
        };
        state.connected = true;
        window.engineUrl = url;
        VaultSecurity.sealUpload = async () => true;
        window.requestFixture = async (path, method, body) => {
          const data = await window.request(path, body);
          if (path.endsWith('/inspect')) data.rails = [];
          if (body.action === 'restore') live = 'new unsaved edit';
          return data;
        };
        const panel = document.createElement('div');
        panel.style.cssText = 'position:fixed;z-index:500;inset:0;background:#333;';
        document.body.appendChild(panel);
        window.testPanel = panel;
        const vcs = state.vcs;
        window.ready = () => !vcs.revisionBusy && !vcs.commitBusy && !vcs.statusBusy;
        window.inspect = () => ({...report,live,pending:state.vcs.editorPending,
          messages:state.vcs.commits.map(c => c.message)});
        window.changeBoard = () => {live = 'B'; markCanvasDirty();};
        await handleReadCurrentPcb({silent:true,autoAnalyze:false});
        await vcsRefreshAll({silent:true});
        const first = state.vcs.headCommit.commit_id;
        window.changeBoard();
        if (!await vcsCommitSnapshot('route')) throw Error(JSON.stringify(report));
        window.restore = () => {vcsRevisionAction('restore',first);};
      };
    `));
    await page.evaluate(args => startTest(args), setup);
    const confirm = async (cancel = false) => {
      await page.click(cancel ? '#btnConfirmCancel' : '#btnConfirmOk');
      await page.waitForFunction(() => ready());
    };
    const inspect = () => page.evaluate(() => inspect());
    await page.evaluate(() => restore());
    await confirm();
    assert.equal((await inspect()).pending, true);
    await page.click('#btnWsvResumeEditorSync');
    await confirm();
    assert.equal((await inspect()).writes, 0);
    assert.equal((await inspect()).live, 'new unsaved edit');
    assert.match((await inspect()).errors.at(-1), /未提交修改/);
    await page.click('#btnWsvForceResumeEditorSync');
    await confirm(true);
    assert.equal(revisions.length, 2);
    await page.click('#btnWsvForceResumeEditorSync');
    await confirm();
    const done = await inspect();
    assert.equal(done.writes, 1, JSON.stringify(done));
    assert.equal(done.saves, 1);
    assert.equal(done.live, 'A');
    assert.equal(done.errors.length, 2, JSON.stringify(done.errors));
    assert.equal(done.pending, false);
    assert.equal(done.messages.length, 3);
    assert.equal(revisions[2].force_editor_sync, true);
    assert.equal(revisions[2].overwrite_confirmed, true);
    await page.evaluate(() => changeBoard());
    await page.fill('#wsvCommitMsgInput', 'after restore');
    await page.click('#btnWsvSubmitCommit');
    await page.waitForFunction(() => ready());
    assert.equal((await inspect()).messages[0], 'after restore');
    assert.equal((await inspect()).messages.length, 4);
    assert.equal(revisions.length, 3);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        )
