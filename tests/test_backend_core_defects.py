"""Regression tests covering backend core defects (server, parser, CLI, version ABI)."""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.cli.main import main as cli_main
from eprjphys.demo import demo_board_path
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.pipeline import resolve_rail_inputs
from eprjphys.server import build_info
from eprjphys.server.http_bridge import ALLOWED_EXTENSIONS, BridgeServer, create_bridge_server
from eprjphys.services import board_service, kit_service

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "public"
MINI4_DIR = FIXTURES_DIR / "mini_4layer.eprj3"
MINI2_EPRO2 = FIXTURES_DIR / "mini_2layer.epro2"


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _zip_dir_bytes(src_dir: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(src_dir.rglob("*")):
            if item.is_file():
                zf.write(item, arcname=item.relative_to(src_dir).as_posix())
    return buf.getvalue()


def _http_post_json(url: str, payload: dict) -> tuple[int, dict]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=15.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Defect 1: Windows duplicate port binding must fail cleanly
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_duplicate_bridge_server_port_binding_fails(tmp_path: Path) -> None:
    port = _pick_free_port()
    srv1 = BridgeServer("127.0.0.1", port, cache_dir=tmp_path / "c1", quiet=True)
    try:
        assert srv1.allow_reuse_address is (os.name != "nt")
        with pytest.raises(OSError):
            BridgeServer("127.0.0.1", port, cache_dir=tmp_path / "c2", quiet=True)
    finally:
        srv1.server_close()


def test_daemon_run_duplicate_port_exits_nonzero(tmp_path: Path) -> None:
    port = _pick_free_port()
    env = os.environ.copy()
    env["EPRJPHYS_HOME"] = str(tmp_path / "home")
    env["EPRJPHYS_WORKSPACES_DIR"] = str(tmp_path / "ws")
    env["EPRJPHYS_OTA_ROOT"] = str(tmp_path / "ota")
    env["DO_NOT_TRACK"] = "1"

    cmd = [
        sys.executable,
        "-m",
        "eprjphys",
        "daemon",
        "run",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--quiet",
    ]
    p1 = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 30.0
        healthy = False
        while time.monotonic() < deadline:
            assert p1.poll() is None, f"Primary daemon exited early: {p1.stderr.read()}"
            try:
                with opener.open(f"http://127.0.0.1:{port}/health", timeout=1.0) as resp:
                    if json.loads(resp.read().decode("utf-8")).get("ok") is True:
                        healthy = True
                        break
            except Exception:
                time.sleep(0.15)
        assert healthy, "Primary daemon did not become healthy"

        p2 = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=15.0,
        )
        assert p2.returncode != 0
        assert '"ok":true' not in p2.stdout.replace(" ", "")
        assert p2.stderr.strip()
    finally:
        if p1.poll() is None:
            p1.terminate()
            try:
                p1.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                p1.kill()
                p1.wait(timeout=3.0)


# ---------------------------------------------------------------------------
# Defect 2: Corrupted .epro2 rejected by parser, /api/v1/inspect, board validate
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_corrupt_epro2_rejected_by_parser_http_and_cli(tmp_path: Path) -> None:
    corrupt_both = tmp_path / "corrupt_both.epro2"
    with zipfile.ZipFile(corrupt_both, "w") as zf:
        zf.writestr("project.json", "{corrupt json")
        zf.writestr("PCB/board.epcb2", "not valid epcb2")

    with pytest.raises(ValueError, match="project.json"):
        load_jlc_board(corrupt_both)

    corrupt_epcb_only = tmp_path / "corrupt_epcb.epro2"
    with zipfile.ZipFile(corrupt_epcb_only, "w") as zf:
        zf.writestr("PCB/board.epcb2", "not valid epcb2")

    with pytest.raises(ValueError, match="record syntax"):
        load_jlc_board(corrupt_epcb_only)

    # HTTP /api/v1/inspect must reject with 400 and emit no board_token.
    srv = create_bridge_server(port=0, host="127.0.0.1", quiet=True, cache_dir=tmp_path / "cache")
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/api/v1/inspect"
        for sample in (corrupt_both, corrupt_epcb_only):
            b64 = base64.b64encode(sample.read_bytes()).decode("ascii")
            code, body = _http_post_json(url, {"filename": sample.name, "content_base64": b64})
            assert code == 400
            assert body.get("ok") is False
            assert not body.get("board_token")
    finally:
        srv.shutdown()
        thread.join(timeout=5.0)
        srv.server_close()

    # CLI board validate must exit non-zero on corrupt .epro2.
    assert cli_main(["board", "validate", str(corrupt_both)]) != 0
    assert cli_main(["board", "validate", str(corrupt_epcb_only)]) != 0


def test_cli_board_validate_fails_when_format_audit_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Syntactically valid LAYER records (no DOCHEAD) parse in load_jlc_board,
    # but audit_jlc_project_format reports RECORD_BEFORE_DOCHEAD (ok=False).
    missing_dochead = tmp_path / "no_dochead.epro2"
    with zipfile.ZipFile(missing_dochead, "w") as zf:
        zf.writestr(
            "PCB/board.epcb2",
            '{"type":"LAYER","id":"[\\"LAYER\\",1]"}||'
            '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|\n'
            '{"type":"LAYER","id":"[\\"LAYER\\",2]"}||'
            '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|\n',
        )

    rc = cli_main(["board", "validate", str(missing_dochead)])
    assert rc != 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid_parse"] is False
    assert out["format_audit"]["ok"] is False
    assert out["format_audit"]["error_count"] >= 1


# ---------------------------------------------------------------------------
# Defect 3: Non-PCB text files rejected as invalid boards
# ---------------------------------------------------------------------------


def test_non_pcb_text_files_rejected_by_parser_and_validate(tmp_path: Path) -> None:
    hosts_file = tmp_path / "hosts"
    hosts_file.write_text("127.0.0.1 localhost\n", encoding="utf-8")

    fake_epcb2 = tmp_path / "readme_as.epcb2"
    fake_epcb2.write_text("# Not a PCB\nJust plain text.\n", encoding="utf-8")

    empty_epcb2 = tmp_path / "empty.epcb2"
    empty_epcb2.write_text("   \n\n", encoding="utf-8")

    candidates = [
        REPO_ROOT / "README.md",
        hosts_file,
        fake_epcb2,
        empty_epcb2,
    ]
    git_config = REPO_ROOT / ".git" / "config"
    if git_config.is_file():
        candidates.append(git_config)

    for path in candidates:
        with pytest.raises(ValueError):
            load_jlc_board(path)
        with pytest.raises(ValueError):
            board_service.run_board_sanity(path)
        assert cli_main(["board", "validate", str(path)]) != 0


# ---------------------------------------------------------------------------
# Defect 4: Packaged .eprj3 upload supported by HTTP bridge and parser
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_packaged_eprj3_upload_and_inspect_succeeds(tmp_path: Path) -> None:
    assert ".eprj3" in ALLOWED_EXTENSIONS

    packaged_bytes = _zip_dir_bytes(MINI4_DIR)
    packaged_path = tmp_path / "mini_4layer.eprj3"
    packaged_path.write_bytes(packaged_bytes)

    board = load_board(packaged_path)
    assert len(board.copper_layers()) == 4
    assert board.name == "mini_4layer_board"

    srv = create_bridge_server(port=0, host="127.0.0.1", quiet=True, cache_dir=tmp_path / "cache")
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/api/v1/inspect"
        b64 = base64.b64encode(packaged_bytes).decode("ascii")
        code, body = _http_post_json(
            url, {"filename": "mini_4layer.eprj3", "content_base64": b64}
        )
        assert code == 200, body
        assert body["ok"] is True
        assert body["board_token"]
        assert body["board_summary"]["counts"]["copper_layers"] == 4

        # Non-zip corrupt .eprj3 upload must be rejected cleanly with HTTP 400.
        bad_b64 = base64.b64encode(b"not a valid eprj3 archive").decode("ascii")
        bad_code, bad_body = _http_post_json(
            url, {"filename": "corrupt.eprj3", "content_base64": bad_b64}
        )
        assert bad_code == 400
        assert bad_body.get("ok") is False
    finally:
        srv.shutdown()
        thread.join(timeout=5.0)
        srv.server_close()


# ---------------------------------------------------------------------------
# Defect 5: Version and ABI fingerprint consistent regardless of import order
# ---------------------------------------------------------------------------


def test_version_and_abi_fingerprint_independent_of_import_order() -> None:
    p_before = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib.util, json; "
                "s=importlib.util.spec_from_file_location('bi','src/eprjphys/server/build_info.py');"
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                "print(json.dumps({'ver': m._resolve_package_version(), "
                "'info_ver': m.get_build_info()['version'], "
                "'abi': m.get_abi_fingerprint()}))"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15.0,
        check=True,
    )
    p_after = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, eprjphys; "
                "from eprjphys.server import build_info as m; "
                "print(json.dumps({'pkg_ver': eprjphys.__version__, "
                "'ver': m._resolve_package_version(), "
                "'info_ver': m.get_build_info()['version'], "
                "'abi': m.get_abi_fingerprint()}))"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15.0,
        check=True,
    )
    before = json.loads(p_before.stdout)
    after = json.loads(p_after.stdout)

    assert (
        before["ver"]
        == after["pkg_ver"]
        == after["ver"]
        == before["info_ver"]
        == after["info_ver"]
    )
    assert before["abi"] == after["abi"]
    assert build_info._resolve_package_version() == after["pkg_ver"]


# ---------------------------------------------------------------------------
# Defect 6: CLI power solve & pipeline reject non-positive / non-finite voltage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_voltage", ["-1", "0", "nan", "inf", "-inf"])
def test_cli_power_solve_rejects_invalid_voltage(bad_voltage: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main(
            [
                "power",
                "solve",
                str(demo_board_path()),
                "--engine",
                "local",
                "--net",
                "3V3",
                "--voltage",
                bad_voltage,
                "--dx-mm",
                "1.0",
            ]
        )
    assert exc_info.value.code == 2


@pytest.mark.parametrize("bad_v", [0.0, -1.0, float("nan"), float("inf"), float("-inf"), True])
def test_resolve_rail_inputs_rejects_nonpositive_or_nonfinite_voltage(bad_v: float | bool) -> None:
    board = load_jlc_board(MINI2_EPRO2)
    with pytest.raises(ValueError, match="voltage_v"):
        resolve_rail_inputs(board, voltage_v=bad_v)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Defect 7: CLI engine metrics --limit & kit_service.run_engine_metrics validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_limit", ["0", "-1", "201"])
def test_cli_engine_metrics_rejects_invalid_limit(bad_limit: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["engine", "metrics", "--limit", bad_limit])
    assert exc_info.value.code == 2


def test_cli_engine_metrics_valid_limit_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["engine", "metrics", "--limit", "5"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True


@pytest.mark.parametrize("bad_limit", [0, -1, 201, True, False])
def test_kit_service_run_engine_metrics_rejects_invalid_limit(bad_limit: int | bool) -> None:
    with pytest.raises(ValueError, match="limit"):
        kit_service.run_engine_metrics(McpRuntimeContext(), limit=bad_limit)
