"""Tests for Job.summary() error fields, redaction, and /api/v1/jobs/list ownership."""

from __future__ import annotations

import json
import time
import urllib.request

import pytest

from eprjphys.server.bridge.server import BridgeServer
from eprjphys.server.jobs import Job, JobRejectedError, Scheduler


class _CodedSolverError(RuntimeError):
    def __init__(self, message: str, *, error_code: str, user_message: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        if user_message is not None:
            self.user_message = user_message


def test_job_summary_includes_sanitized_error_fields_only_for_failed_and_timed_out() -> None:
    ok_job = Job(
        client="panel-1", label="物理分析", lane="interactive", key=None, state="SUCCEEDED"
    )
    ok_summary = ok_job.summary("panel-1")
    assert "error_code" not in ok_summary
    assert "error_summary" not in ok_summary

    cancelled_job = Job(
        client="panel-1",
        label="物理分析",
        lane="interactive",
        key=None,
        state="CANCELLED",
        error=JobRejectedError("CANCELLED"),
    )
    cancel_summary = cancelled_job.summary("panel-1")
    assert "error_code" not in cancel_summary
    assert "error_summary" not in cancel_summary

    secret_hex = "a" * 64
    leaky_err = _CodedSolverError(
        (
            f"Solver failed on {'/' + 'Users/alice/private/secret_board.epro2'} "
            f"X-EprjPhys-Vault-Key: {secret_hex} Bearer super_secret_token_12345 "
            f"session_id=sess-secret-999"
        ),
        error_code="SOLVER_CONVERGENCE_FAILED",
    )
    failed_job = Job(
        client="panel-1",
        label="物理分析",
        lane="interactive",
        key=None,
        state="FAILED",
        error=leaky_err,
    )
    failed_summary = failed_job.summary("panel-1")
    assert failed_summary["error_code"] == "SOLVER_CONVERGENCE_FAILED"
    summary_text = str(failed_summary["error_summary"])
    assert secret_hex not in summary_text
    assert "X-EprjPhys-Vault-Key" not in summary_text
    assert "super_secret_token_12345" not in summary_text
    assert "sess-secret-999" not in summary_text
    assert "secret_board.epro2" not in summary_text
    assert "[REDACTED]" in summary_text
    assert "<board-file>" in summary_text

    timed_out_job = Job(
        client="panel-1",
        label="扫描地回流",
        lane="normal",
        key=None,
        state="TIMED_OUT",
        error=JobRejectedError("TIMED_OUT"),
    )
    to_summary = timed_out_job.summary("panel-1")
    assert to_summary["error_code"] == "TIMED_OUT"
    assert "超时" in str(to_summary["error_summary"])


def test_scheduler_snapshot_exposes_recent_error_reasons_and_mine_ownership() -> None:
    sched = Scheduler(capacity=1, default_run_timeout_s=0.05)

    def _fail() -> None:
        raise _CodedSolverError(
            "mesh singularity", error_code="MESH_FAILED", user_message="网格奇异，无法收敛"
        )

    with pytest.raises(_CodedSolverError):
        sched.run("panel-A", "物理分析", _fail, lane="interactive")

    import threading

    started = threading.Event()
    done = threading.Event()

    def _timeout() -> None:
        started.set()
        done.wait(timeout=5.0)

    def _watchdog() -> None:
        started.wait(timeout=5.0)
        time.sleep(0.06)
        try:
            sched.enforce_deadlines()
        finally:
            done.set()

    wd = threading.Thread(target=_watchdog, daemon=True)
    wd.start()
    with pytest.raises(JobRejectedError, match="TIMED_OUT"):
        sched.run("mcp-B", "扫描电源轨", _timeout, lane="normal")
    wd.join(timeout=5.0)

    snap_a = sched.snapshot("panel-A")
    recent_a = snap_a["recent"]
    assert len(recent_a) == 2

    # Most recent first: timed-out job owned by mcp-B
    assert recent_a[0]["state"] == "TIMED_OUT"
    assert recent_a[0]["error_code"] == "TIMED_OUT"
    assert recent_a[0]["error_summary"]
    assert recent_a[0]["mine"] is False

    # Previous job: failed job owned by panel-A
    assert recent_a[1]["state"] == "FAILED"
    assert recent_a[1]["error_code"] == "MESH_FAILED"
    assert recent_a[1]["error_summary"] == "网格奇异，无法收敛"
    assert recent_a[1]["mine"] is True

    snap_b = sched.snapshot("mcp-B")
    assert snap_b["recent"][0]["mine"] is True
    assert snap_b["recent"][1]["mine"] is False


@pytest.mark.integration
def test_jobs_list_endpoint_returns_error_code_error_summary_and_mine() -> None:
    server = BridgeServer(("127.0.0.1", 0))
    import threading

    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        def _boom() -> None:
            raise _CodedSolverError(
                "solver crash", error_code="SOLVER_BOOM", user_message="求解器内部异常"
            )

        with pytest.raises(_CodedSolverError):
            server.scheduler.run("panel-session-1", "物理分析", _boom, lane="interactive")

        port = server.server_address[1]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/jobs/list",
            headers={"X-EprjPhys-Client-Id": "panel-session-1"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        assert payload["ok"] is True
        assert payload["recent"]
        entry = payload["recent"][0]
        assert entry["state"] == "FAILED"
        assert entry["error_code"] == "SOLVER_BOOM"
        assert entry["error_summary"] == "求解器内部异常"
        assert entry["mine"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
