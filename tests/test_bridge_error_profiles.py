"""Unit and integration tests for declarative VCS/CI routes and unified bridge error profiles."""

from __future__ import annotations

import http.client
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.envelope import EnvelopeError
from eprjphys.core.vault_crypto import VaultDecryptionError
from eprjphys.server.bridge.common import (
    VAULT_ACCESS_HINT,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    VaultAccessDeniedError,
)
from eprjphys.server.bridge.errors import map_exception_to_response
from eprjphys.server.bridge.handlers_vcs import VcsController
from eprjphys.server.bridge.router import BRIDGE_ROUTE_TABLE, build_bridge_route_table
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import JobRejectedError
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.store import (
    IntegrityError,
    LockConflictError,
    ProtectedBranchError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)
from helpers.bridge_http import serve_bridge

EXPECTED_VCS_CI_POST_ROUTES: frozenset[str] = frozenset(
    {
        "/api/v1/vcs/init",
        "/api/v1/vcs/status",
        "/api/v1/vcs/log",
        "/api/v1/vcs/commit",
        "/api/v1/vcs/branches",
        "/api/v1/vcs/tags",
        "/api/v1/vcs/revision",
        "/api/v1/vcs/checkout",
        "/api/v1/vcs/locks",
        "/api/v1/vcs/diff",
        "/api/v1/vcs/visual-diff",
        "/api/v1/vcs/ledger",
        "/api/v1/vcs/reviews",
        "/api/v1/ci/run",
        "/api/v1/ci/templates",
        "/api/v1/ci/manifest/read",
        "/api/v1/ci/manifest/save",
    }
)


class _RecordingHandler:
    def __init__(self) -> None:
        self.json_calls: list[tuple[int, dict[str, Any]]] = []
        self.error_calls: list[tuple[int, Exception | str, str | None]] = []

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        **_kwargs: Any,
    ) -> None:
        self.json_calls.append((int(status), payload))

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        self.error_calls.append((int(status), exc, error_type))


class _RecordingBoardController:
    def __init__(self) -> None:
        self.confirm_calls: list[LargeProjectConfirmRequiredError] = []

    def _send_large_project_confirm_required(
        self,
        exc: LargeProjectConfirmRequiredError,
    ) -> None:
        self.confirm_calls.append(exc)


class _FakeContext:
    def __init__(self) -> None:
        self.handler = _RecordingHandler()
        self.board = _RecordingBoardController()


@pytest.mark.unit
def test_vcs_and_ci_routes_registered_declaratively_without_legacy_dispatcher() -> None:
    assert not hasattr(VcsController, "_dispatch_vcs_or_ci")

    table = build_bridge_route_table()
    vcs_ci_specs = {
        spec.path: spec
        for spec in table.routes
        if spec.method == "POST"
        and (spec.path.startswith("/api/v1/vcs/") or spec.path.startswith("/api/v1/ci/"))
    }
    assert set(vcs_ci_specs.keys()) == EXPECTED_VCS_CI_POST_ROUTES
    assert len(vcs_ci_specs) == 17

    for path, spec in vcs_ci_specs.items():
        assert spec.host_exempt is True, path
        assert spec.error_profile == "vcs", path
        assert BRIDGE_ROUTE_TABLE.match("POST", path) is not None

    # GET /api/v1/ci/progress remains host-exempt with standard error profile.
    progress_spec = BRIDGE_ROUTE_TABLE.match("GET", "/api/v1/ci/progress")
    assert progress_spec is not None
    assert progress_spec.host_exempt is True
    assert progress_spec.error_profile == "standard"


@pytest.mark.unit
def test_error_profiles_vault_and_envelope_contracts() -> None:
    # VaultDecryptionError: standard -> VAULT_ACCESS_DENIED, vcs -> VCS_VAULT_LOCKED.
    ctx_std = _FakeContext()
    res_std = map_exception_to_response(VaultDecryptionError("bad key"), ctx_std, profile="standard")
    assert res_std.obs_status == "failed"
    assert res_std.obs_error_code == "VAULT_ACCESS_DENIED"
    status, payload = ctx_std.handler.json_calls[-1]
    assert status == 403
    assert payload["error_code"] == "VAULT_ACCESS_DENIED"
    assert payload["message"] == VAULT_ACCESS_HINT

    ctx_vcs = _FakeContext()
    res_vcs = map_exception_to_response(VaultDecryptionError("bad key"), ctx_vcs, profile="vcs")
    assert res_vcs.obs_status == "failed"
    assert res_vcs.obs_error_code == "VCS_VAULT_LOCKED"
    status, payload = ctx_vcs.handler.json_calls[-1]
    assert status == 403
    assert payload["error_code"] == "VCS_VAULT_LOCKED"
    assert payload["error"] == {"code": "VCS_VAULT_LOCKED", "message": "Vault locked", "details": {}}

    # VaultAccessDeniedError: both 403 VAULT_ACCESS_DENIED, vcs nests error object.
    ctx_std2 = _FakeContext()
    res_std2 = map_exception_to_response(VaultAccessDeniedError(), ctx_std2, profile="standard")
    assert res_std2.obs_error_code == "VAULT_ACCESS_DENIED"
    assert ctx_std2.handler.json_calls[-1][0] == 403
    assert isinstance(ctx_std2.handler.json_calls[-1][1]["error"], str)

    ctx_vcs2 = _FakeContext()
    res_vcs2 = map_exception_to_response(VaultAccessDeniedError(), ctx_vcs2, profile="vcs")
    assert res_vcs2.obs_error_code == "VAULT_ACCESS_DENIED"
    assert ctx_vcs2.handler.json_calls[-1][0] == 403
    assert ctx_vcs2.handler.json_calls[-1][1]["error"]["code"] == "VAULT_ACCESS_DENIED"

    # EnvelopeError: standard -> make_error_envelope, vcs -> nested VCS error with lowercase code.
    env_exc = EnvelopeError("Malformed JSON body", error_code="ENVELOPE_BAD_JSON")
    ctx_env_std = _FakeContext()
    res_env_std = map_exception_to_response(env_exc, ctx_env_std, profile="standard")
    assert res_env_std.obs_error_code == "ENVELOPE_BAD_JSON"
    st_env_std, body_env_std = ctx_env_std.handler.json_calls[-1]
    assert st_env_std == HTTPStatus.BAD_REQUEST
    assert body_env_std["error_type"] == "EnvelopeError"
    assert body_env_std["error_code"] == "ENVELOPE_BAD_JSON"

    ctx_env_vcs = _FakeContext()
    res_env_vcs = map_exception_to_response(env_exc, ctx_env_vcs, profile="vcs")
    assert res_env_vcs.obs_error_code == "envelope_bad_json"
    st_env_vcs, body_env_vcs = ctx_env_vcs.handler.json_calls[-1]
    assert st_env_vcs == HTTPStatus.BAD_REQUEST
    assert body_env_vcs["error_code"] == "envelope_bad_json"
    assert body_env_vcs["error"]["code"] == "envelope_bad_json"


@pytest.mark.unit
def test_error_profiles_vcs_errors_large_project_and_solver_worker() -> None:
    vcs_cases: list[tuple[Exception, int, str]] = [
        (LockConflictError("locked"), 409, "lock_conflict"),
        (StaleBaseError("stale"), 409, "stale_base"),
        (TagGateError("gate failed"), 409, "tag_gate_failed"),
        (ProtectedBranchError("main", "main"), 403, "VCS_PROTECTED_BRANCH"),
        (RepoNotInitializedError(Path("/tmp/not_init")), 400, "not_initialized"),
        (RefNotFoundError("no ref"), 404, "ref_not_found"),
        (IntegrityError("corrupt"), 500, "integrity_error"),
        (VcsError("vault locked", error_code="VCS_VAULT_LOCKED"), 403, "VCS_VAULT_LOCKED"),
        (VcsError("branch exists", error_code="VCS_BRANCH_EXISTS"), 409, "branch_exists"),
        (VcsError("tag exists", error_code="VCS_TAG_EXISTS"), 409, "tag_exists"),
        (VcsError("exp missing", error_code="VCS_EXP_NOT_FOUND"), 404, "exp_not_found"),
        (VcsError("generic", error_code="VCS_CUSTOM_ERR"), 400, "vcs_custom_err"),
        (FileNotFoundError("missing.epro2"), 404, "file_not_found"),
        (BridgeValidationError("bad field"), 400, "bad_request"),
    ]
    for exc, expected_status, expected_code in vcs_cases:
        ctx = _FakeContext()
        res = map_exception_to_response(exc, ctx, profile="vcs")
        assert res.obs_status == "failed"
        assert res.obs_error_code == expected_code
        status, payload = ctx.handler.json_calls[-1]
        assert status == expected_status, f"{exc!r}: got {status}"
        assert payload["error_code"] == expected_code
        assert payload["error"]["code"] == expected_code

    # LargeProjectConfirmRequiredError delegates to board controller in both profiles.
    lp_exc = LargeProjectConfirmRequiredError(
        {"is_large": True, "score": 9.5, "reasons": ["many pads"]},
        {"tier": "standard"},
    )
    for profile in ("standard", "vcs"):
        ctx = _FakeContext()
        res = map_exception_to_response(lp_exc, ctx, profile=profile)  # type: ignore[arg-type]
        assert res.obs_error_code == "LARGE_PROJECT_CONFIRM_REQUIRED"
        assert ctx.board.confirm_calls == [lp_exc]

    # SolverWorkerError produces identical envelope across both profiles.
    sw_exc = SolverWorkerError("worker timed out", error_code="SOLVER_WORKER_TIMEOUT")
    for profile in ("standard", "vcs"):
        ctx = _FakeContext()
        res = map_exception_to_response(sw_exc, ctx, profile=profile)  # type: ignore[arg-type]
        assert res.obs_error_code == "SOLVER_WORKER_TIMEOUT"
        status, payload = ctx.handler.json_calls[-1]
        assert status == 504
        assert payload["error_type"] == "SolverWorkerError"
        assert payload["error_code"] == "SOLVER_WORKER_TIMEOUT"

    # JobRejectedError (CANCELLED) carries request_id and run_state.
    ctx_cancel = _FakeContext()
    res_cancel = map_exception_to_response(
        JobRejectedError("CANCELLED"), ctx_cancel, profile="vcs", req_id="solve-xyz"
    )
    assert res_cancel.obs_error_code == "CANCELLED"
    st_c, body_c = ctx_cancel.handler.json_calls[-1]
    assert st_c == 409
    assert body_c["run_state"] == "cancelled"
    assert body_c["request_id"] == "solve-xyz"


@pytest.mark.integration
def test_http_bridge_vcs_and_standard_error_envelopes_over_http(tmp_path) -> None:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "cache",
    )
    with serve_bridge(server):
        host, port = server.server_address[:2]

        # VCS route with missing repo_root returns VCS nested error envelope.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        try:
            conn.request(
                "POST",
                "/api/v1/vcs/log",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()
        assert resp.status == 400
        assert body["ok"] is False
        assert body["error_code"] == "bad_request"
        assert isinstance(body["error"], dict)
        assert body["error"]["code"] == "bad_request"

        # Standard route with malformed JSON returns standard error response.
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        try:
            conn.request(
                "POST",
                "/api/v1/sessions/register",
                body=b"{not-json",
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()
        assert resp.status == 400
        assert body["ok"] is False
        assert not isinstance(body.get("error"), dict)


@pytest.mark.unit
def test_http_bridge_lazy_import_avoids_heavy_dependencies() -> None:
    import subprocess
    import sys

    code = (
        "import sys, eprjphys.server.http_bridge as hb; "
        "heavy = {'numpy', 'yaml', 'eprjphys.pipeline'} & set(sys.modules); "
        "assert not heavy, f'Unexpected eager imports: {sorted(heavy)}'; "
        "assert hb.TELEMETRY_INGEST_ROUTE == '/api/v1/telemetry/ingest'; "
        "assert 'BridgeServer' in dir(hb); "
        "assert hb.DEFAULT_HOST == '127.0.0.1'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


@pytest.mark.unit
def test_server_package_exports_bypass_http_bridge() -> None:
    import subprocess
    import sys

    code = (
        "import sys; "
        "from eprjphys.server import DEFAULT_HOST, DEFAULT_PORT, MAX_BODY_BYTES, BoardCache; "
        "assert DEFAULT_HOST == '127.0.0.1'; "
        "assert DEFAULT_PORT > 0 and MAX_BODY_BYTES > 0; "
        "assert BoardCache is not None; "
        "assert 'eprjphys.server.http_bridge' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout

