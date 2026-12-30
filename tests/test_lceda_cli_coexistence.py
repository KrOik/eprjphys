"""Unit tests for LcedaCliClient coexistence, hidden server, version probe, 3D export & DNT."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters.lceda_cli import (
    ISOLATED_CWD_DIRNAME,
    POUR_EMPTY_FILL_CODE,
    LcedaCliClient,
    LcedaCliCrashError,
    LcedaCliTimeoutError,
    diagnose_import_changes_result,
    get_isolated_lceda_cwd,
    resolve_lceda_cli_executable,
)
from eprjphys.core.telemetry import (
    ENV_DO_NOT_TRACK,
    ENV_HOME,
    reset_default_tracker,
)


def _proc(stdout: str, stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["lceda-pro"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_resolve_executable_supports_both_env_vars_and_precedence(tmp_path: Path) -> None:
    lceda_bin = tmp_path / "lceda-pro.exe"
    easyeda_bin = tmp_path / "easyeda-pro.exe"
    lceda_bin.write_bytes(b"")
    easyeda_bin.write_bytes(b"")

    assert resolve_lceda_cli_executable(env={"LCEDA_PRO_CLI": str(lceda_bin)}) == str(lceda_bin)
    assert resolve_lceda_cli_executable(env={"EASYEDA_PRO_CLI": str(easyeda_bin)}) == str(
        easyeda_bin
    )
    # LCEDA_PRO_CLI takes precedence over EASYEDA_PRO_CLI.
    assert resolve_lceda_cli_executable(
        env={"LCEDA_PRO_CLI": str(lceda_bin), "EASYEDA_PRO_CLI": str(easyeda_bin)}
    ) == str(lceda_bin)


def test_ensure_hidden_server_spawns_owner_in_isolated_cwd_and_polls(tmp_path: Path) -> None:
    recorded_cwds: list[str] = []
    spawned: list[tuple[list[str], dict[str, Any]]] = []
    doctor_calls = {"count": 0}

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cwds.append(str(kwargs.get("cwd") or ""))
        if cmd[1] == "doctor":
            doctor_calls["count"] += 1
            # First two doctor calls report disconnected; third reports connected.
            connected = doctor_calls["count"] >= 3
            return _proc(json.dumps({"ok": True, "value": {"connected": connected}}))
        return _proc(json.dumps({"ok": True, "value": None}))

    def fake_spawner(cmd: list[str], **kwargs: Any) -> object:
        spawned.append((list(cmd), dict(kwargs)))
        return object()

    client = LcedaCliClient(
        runner=fake_runner,
        spawner=fake_spawner,
        sleep_fn=lambda _dt: None,
    )
    status = client.ensure_hidden_server(ready_timeout_s=5.0, poll_interval_s=0.1)
    assert status["started"] is True
    assert status["connected"] is True
    assert len(spawned) == 1
    assert spawned[0][0] == ["lceda-pro", "--owner"]
    expected_cwd = str(get_isolated_lceda_cwd())
    assert spawned[0][1]["cwd"] == expected_cwd
    assert ISOLATED_CWD_DIRNAME in expected_cwd
    if os.name == "nt":
        assert spawned[0][1]["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    assert all(cwd == expected_cwd for cwd in recorded_cwds)

    # When already connected, ensure_hidden_server must NOT spawn again.
    status2 = client.ensure_hidden_server()
    assert status2["started"] is False
    assert len(spawned) == 1


def test_ensure_hidden_server_times_out_when_bridge_never_connects() -> None:
    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _proc(json.dumps({"ok": True, "value": {"connected": False}}))

    client = LcedaCliClient(
        runner=fake_runner,
        spawner=lambda _cmd, **_kw: object(),
        sleep_fn=lambda _dt: None,
    )
    with pytest.raises(LcedaCliTimeoutError):
        client.ensure_hidden_server(ready_timeout_s=0.2, poll_interval_s=0.1)


def test_cold_bridge_retry_and_deterministic_session_close_only_own_session(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []
    open_attempts = {"n": 0}

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if cmd[1] == "doctor":
            return _proc(json.dumps({"ok": True, "value": {"connected": True}}))
        if cmd[1] == "open":
            open_attempts["n"] += 1
            if open_attempts["n"] == 1:
                return _proc(
                    json.dumps(
                        {
                            "ok": False,
                            "error": {"code": "BRIDGE_NOT_READY", "message": "ECONNREFUSED"},
                        }
                    )
                )
            return _proc(json.dumps({"ok": True, "value": {"session": "cli-own-42"}}))
        if cmd[1:3] == ["session", "close"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        return _proc(json.dumps({"ok": True, "value": None}))

    client = LcedaCliClient(runner=fake_runner, sleep_fn=lambda _dt: None)
    with (
        pytest.raises(RuntimeError, match="boom"),
        client.managed_session(tmp_path / "demo.eprj3", headless=True) as sid,
    ):
        assert sid == "cli-own-42"
        raise RuntimeError("boom")

    assert open_attempts["n"] == 2
    close_cmds = [c for c in calls if c[1:3] == ["session", "close"]]
    assert len(close_cmds) == 1
    assert "--session" in close_cmds[0] and "cli-own-42" in close_cmds[0]
    assert "--destroy" in close_cmds[0] and "true" in close_cmds[0]


def test_authoritative_editor_version_probe_cached_per_session() -> None:
    invoke_count = {"n": 0}

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "invoke":
            invoke_count["n"] += 1
            assert "getEditorCurrentVersion(true)" in " ".join(cmd)
            return _proc(json.dumps({"ok": True, "value": "4.1.126.20260401"}))
        if cmd[1:3] == ["session", "close"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        return _proc(json.dumps({"ok": True, "value": None}))

    client = LcedaCliClient(runner=fake_runner)
    v1 = client.get_editor_version("sess-1")
    v2 = client.get_editor_version("sess-1")
    assert v1 == "4.1.126.20260401"
    assert v2 == "4.1.126.20260401"
    assert invoke_count["n"] == 1

    # Closing session clears cache.
    client.close_session("sess-1", destroy=True)
    v3 = client.get_editor_version("sess-1")
    assert v3 == "4.1.126.20260401"
    assert invoke_count["n"] == 2


def test_export_3d_component_obj_and_metadata(tmp_path: Path) -> None:
    obj_payload = b"# test obj\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
    encoded = base64.b64encode(obj_payload).decode("ascii")
    invoked_snippets: list[str] = []

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "doctor":
            return _proc(json.dumps({"ok": True, "value": {"connected": True}}))
        if cmd[1] == "open":
            return _proc(json.dumps({"ok": True, "value": {"session": "sess-3d"}}))
        if cmd[1:3] == ["session", "close"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        if cmd[1] == "invoke":
            joined = " ".join(cmd)
            invoked_snippets.append(joined)
            if "getEditorCurrentVersion" in joined:
                return _proc(json.dumps({"ok": True, "value": "4.1.126"}))
            return _proc(
                json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "fileBase64": encoded,
                            "components": [
                                {
                                    "designator": "U1",
                                    "layer": 1,
                                    "x": 100,
                                    "y": 200,
                                    "model3dUuid": "m3d_u1",
                                }
                            ],
                        },
                    }
                )
            )
        return _proc(json.dumps({"ok": True, "value": None}))

    out_obj = tmp_path / "out" / "board.obj"
    client = LcedaCliClient(runner=fake_runner)
    res = client.export_3d_component_obj(tmp_path / "demo.eprj3", "MainPCB", out_obj)
    assert res["ok"] is True
    assert res["editor_version"] == "4.1.126"
    assert res["component_count"] == 1
    assert out_obj.read_bytes() == obj_payload
    assert any("get3DFile" in s and "Component Model" in s for s in invoked_snippets)
    assert any("pcb_PrimitiveComponent.getAll" in s for s in invoked_snippets)
    snippet = next(s for s in invoked_snippets if "rawComps.length" in s)
    assert snippet.index("rawComps.length >= 1000") < snippet.index(
        "eda.pcb_ManufactureData.get3DFile"
    )
    assert "getState_Model3D()" in snippet
    assert "setState_Model3D" not in snippet


@pytest.mark.parametrize(
    ("payload", "pattern"),
    [
        ({}, "no OBJ"),
        ({"objText": "v 0 0 0\n"}, "malformed"),
        ({"objText": "v 0 0 0\nf 1 2 3\n"}, "malformed"),
        ({"error": "LARGE_ASSEMBLY"}, "--obj"),
        ({"error": "PCB_NOT_FOUND"}, "PCB"),
        ({"error": "NO_INVENTORY"}, "components"),
    ],
)
def test_3d_failed_refresh_never_reuses_or_overwrites_cached_obj(
    tmp_path: Path, payload: dict[str, Any], pattern: str
) -> None:
    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        version_call = "getEditorCurrentVersion" in " ".join(cmd)
        return _proc(json.dumps({"ok": True, "value": "4.1.126" if version_call else payload}))

    out_obj = tmp_path / "board.obj"
    out_obj.write_bytes(b"existing")
    client = LcedaCliClient(runner=fake_runner)
    with pytest.raises(LcedaCliCrashError, match=pattern):
        client.export_3d_component_obj(
            tmp_path / "project.epro2", "Main", out_obj, session_id="test"
        )
    assert out_obj.read_bytes() == b"existing"


def test_pour_rebuild_empty_fill_returns_error_code_and_suggestion() -> None:
    def empty_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _proc(json.dumps({"ok": True, "value": {"count": 2, "filledPolygons": 0}}))

    client_empty = LcedaCliClient(runner=empty_runner)
    res_all = client_empty.pour_rebuild_all("s1")
    assert res_all.ok is False
    assert res_all.error_code == POUR_EMPTY_FILL_CODE
    assert res_all.filled_polygon_count == 0
    assert res_all.suggestion and "inset" in res_all.suggestion.lower()

    res_layer = client_empty.pour_rebuild_by_layer("s1", [1, 2])
    assert res_layer.ok is False
    assert res_layer.error_code == POUR_EMPTY_FILL_CODE

    def ok_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _proc(json.dumps({"ok": True, "value": {"count": 2, "filledPolygons": 4}}))

    res_ok = LcedaCliClient(runner=ok_runner).pour_rebuild_all("s1")
    assert res_ok.ok is True
    assert res_ok.error_code is None
    assert res_ok.filled_polygon_count == 4


def test_diagnose_import_changes_result() -> None:
    # Page UUID passed instead of schematic UUID.
    diag_page = diagnose_import_changes_result(
        "page-uuid-1",
        0,
        schematic_uuids=["sch-uuid-1"],
        page_uuids=["page-uuid-1"],
    )
    assert diag_page.ok is False
    assert diag_page.error_code == "WRONG_UUID_PAGE_INSTEAD_OF_SCHEMATIC"

    # Zero footprints with unbound devices.
    diag_zero = diagnose_import_changes_result(
        "sch-uuid-1",
        {"importedCount": 0},
        schematic_uuids=["sch-uuid-1"],
        page_uuids=["page-uuid-1"],
        devices=[
            {"designator": "U1", "footprint": "fp_qfn"},
            {"designator": "R1", "footprint": ""},
        ],
    )
    assert diag_zero.ok is False
    assert diag_zero.error_code == "IMPORT_ZERO_FOOTPRINTS_UNBOUND_DEVICES"
    assert diag_zero.missing_footprint_refs == ("R1",)

    # Healthy import.
    diag_ok = diagnose_import_changes_result(
        "sch-uuid-1",
        {"importedCount": 12},
        schematic_uuids=["sch-uuid-1"],
        page_uuids=["page-uuid-1"],
    )
    assert diag_ok.ok is True
    assert diag_ok.imported_count == 12


def test_zero_pii_telemetry_and_do_not_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_project = tmp_path / "SecretCustomerBoard_X99.eprj3"
    out_obj = tmp_path / "out_secret.obj"
    obj_b64 = base64.b64encode(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n").decode("ascii")

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "doctor":
            return _proc(json.dumps({"ok": True, "value": {"connected": True}}))
        if cmd[1] == "open":
            return _proc(json.dumps({"ok": True, "value": {"session": "sess-t"}}))
        if cmd[1:3] == ["session", "close"]:
            return _proc(json.dumps({"ok": True, "value": True}))
        if cmd[1] == "invoke":
            if "getEditorCurrentVersion" in " ".join(cmd):
                return _proc(json.dumps({"ok": True, "value": "4.1.126"}))
            return _proc(
                json.dumps(
                    {
                        "ok": True,
                        "value": {
                            "fileBase64": obj_b64,
                            "components": [{"designator": "U_SECRET_1", "net": "VCC_SECRET_RAIL"}],
                        },
                    }
                )
            )
        return _proc(json.dumps({"ok": True, "value": None}))

    # 1. DO_NOT_TRACK=1 disables telemetry completely.
    dnt_home = tmp_path / "telemetry_dnt"
    monkeypatch.setenv(ENV_HOME, str(dnt_home))
    monkeypatch.setenv(ENV_DO_NOT_TRACK, "1")
    reset_default_tracker()
    try:
        LcedaCliClient(runner=fake_runner).export_3d_component_obj(secret_project, "Main", out_obj)
        spool = dnt_home / "spool.jsonl"
        assert not spool.exists() or spool.read_text(encoding="utf-8").strip() == ""
    finally:
        reset_default_tracker()

    # 2. When enabled, telemetry records coarse events with zero PII (no path/refdes/net).
    enabled_home = tmp_path / "telemetry_on"
    monkeypatch.setenv(ENV_HOME, str(enabled_home))
    monkeypatch.delenv(ENV_DO_NOT_TRACK, raising=False)
    reset_default_tracker()
    try:
        from eprjphys.core.telemetry import get_telemetry_tracker

        get_telemetry_tracker().set_privacy(enabled=True)
        LcedaCliClient(runner=fake_runner).export_3d_component_obj(secret_project, "Main", out_obj)
        spool = enabled_home / "spool.jsonl"
        assert spool.is_file()
        raw_spool = spool.read_text(encoding="utf-8")
        assert "lceda.export_3d" in raw_spool
        assert "4.1.x" in raw_spool
        assert "SecretCustomerBoard_X99" not in raw_spool
        assert "U_SECRET_1" not in raw_spool
        assert "VCC_SECRET_RAIL" not in raw_spool
    finally:
        reset_default_tracker()
