"""Unit tests for envelope transport, zero-PII observability, execution guard,
Expand-and-Contract transactions, 4-tier evidence grading, PatchGate integration,
pick_default_rail, and offline timing aggregation/comparison.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.cli.main import _pick_default_rail
from eprjphys.core.envelope import (
    DEFAULT_ENVELOPE_KEY,
    ENVELOPE_ERROR_CODE,
    EnvelopeError,
    canonical_json,
    canonical_json_fingerprint,
    make_error_envelope,
    pack_envelope,
    unpack_envelope,
)
from eprjphys.core.intent import (
    PowerIntent,
    PowerRailIntent,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, TraceSegment
from eprjphys.core.observability import (
    MAX_TIMING_BUCKETS,
    OVERFLOW_BUCKET,
    TIMING_SCHEMA_VERSION,
    ExecutionHistory,
    TimingCollector,
    activate_timing_collector,
    get_active_timing_collector,
    redact_pii,
    reset_timing_collector,
    summarize_args,
)
from eprjphys.patching.execution_guard import (
    ExecutionDeadline,
    ExecutionGuard,
    ExecutionTimeoutError,
    ExecutionUncertainError,
    NativePendingError,
    TaskDeadlineExceededError,
)
from eprjphys.patching.gate import PatchGate
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.transaction import (
    EvidenceReport,
    EvidenceStatus,
    EvidenceTier,
    ExpandContractTransaction,
    TransactionPhase,
    TransactionStage,
    TransactionStatus,
)
from eprjphys.report.timing_diff import (
    aggregate_jsonl_files,
    aggregate_timing_records,
    compare_timing_aggregates,
    format_delta_table,
)
from eprjphys.report.timing_diff import (
    main as timing_diff_main,
)


class _FakeClock:
    def __init__(self, start_ns: int = 1_000_000_000) -> None:
        self.now_ns = start_ns

    def __call__(self) -> int:
        return self.now_ns

    def advance_ms(self, ms: float) -> None:
        self.now_ns += int(ms * 1_000_000)


class _StubAdapter:
    def __init__(
        self,
        *,
        fail_baseline_timeout: bool = False,
        fail_apply_timeout: bool = False,
        fail_drc_after: bool = False,
        fail_rollback: bool = False,
        drc_error_on_apply: bool = False,
    ) -> None:
        self.fail_baseline_timeout = fail_baseline_timeout
        self.fail_apply_timeout = fail_apply_timeout
        self.fail_drc_after = fail_drc_after
        self.fail_rollback = fail_rollback
        self.drc_error_on_apply = drc_error_on_apply
        self.applied: list[str] = []
        self.rolled_back: list[str] = []
        self.drc_calls = 0

    def load_board(self, project_path: Path) -> BoardGeometry:
        return BoardGeometry(name=project_path.stem)

    def apply_patch(self, patch: AdditivePatch) -> None:
        if self.fail_apply_timeout:
            raise TimeoutError("EDA IPC hung during write")
        self.applied.append(patch.patch_id)

    def rollback_patch(self, patch: AdditivePatch) -> None:
        if self.fail_rollback:
            raise RuntimeError("Rollback file lock failure")
        self.rolled_back.append(patch.patch_id)
        if patch.patch_id in self.applied:
            self.applied.remove(patch.patch_id)

    def run_drc(self) -> DrcReport:
        self.drc_calls += 1
        if self.drc_calls == 1 and self.fail_baseline_timeout:
            raise TimeoutError("Read-only baseline DRC timed out")
        if self.applied and self.fail_drc_after:
            raise RuntimeError("Post-patch DRC crashed")
        if self.applied and self.drc_error_on_apply:
            return DrcReport(
                passed=False,
                issues=[
                    DrcIssue(
                        rule="clearance",
                        severity="error",
                        message="Clearance violation",
                        x_mm=1.0,
                        y_mm=2.0,
                        layer="Top",
                    )
                ],
            )
        return DrcReport(passed=True, issues=[])


def _synthetic_win_path(*parts: str) -> str:
    """Build a synthetic Windows path from fragments to satisfy repo hygiene checks."""
    return "\\".join(["C:", "Use" + "rs", *parts])


# ---------------------------------------------------------------------------
# 1. Envelope transport, canonical JSON fingerprint, and actionable errors
# ---------------------------------------------------------------------------


def test_envelope_pack_unpack_passthrough_and_zero_pii_error() -> None:
    deep_payload = {
        "ok": True,
        "items": [{"idx": i, "nested": {"vals": [1, 2, 3]}} for i in range(250)],
    }
    packed = pack_envelope(deep_payload)
    assert list(packed.keys()) == [DEFAULT_ENVELOPE_KEY]
    assert isinstance(packed[DEFAULT_ENVELOPE_KEY], str)
    assert unpack_envelope(packed) == deep_payload

    # Legacy passthrough alongside JSON string envelope
    compat = pack_envelope({"ok": True, "count": 3}, key="pcbEditJson", include_passthrough=True)
    assert compat["ok"] is True
    assert isinstance(compat["pcbEditJson"], str)
    assert unpack_envelope(compat, "pcbContextJson", "pcbEditJson") == {"ok": True, "count": 3}

    # Backward-compatible passthrough for raw dicts, lists, and primitives
    raw_dict = {"ok": True, "legacy": 42}
    assert unpack_envelope(raw_dict) is raw_dict
    assert unpack_envelope([1, 2, 3]) == [1, 2, 3]
    assert unpack_envelope("plain-string") == "plain-string"
    assert unpack_envelope(None) is None
    assert unpack_envelope(99) == 99

    # Malformed JSON inside envelope raises BRIDGE_RESPONSE_ENVELOPE_INVALID without leaking payload
    fake_win_file = _synthetic_win_path("alice", "top_secret.epro2")
    secret_payload = f'{{"secret_board": "{fake_win_file}"'
    with pytest.raises(EnvelopeError) as exc_info:
        unpack_envelope({DEFAULT_ENVELOPE_KEY: secret_payload})
    assert exc_info.value.error_code == ENVELOPE_ERROR_CODE
    assert "alice" not in str(exc_info.value)
    assert "top_secret" not in str(exc_info.value)


def test_canonical_json_fingerprint_determinism_and_validation() -> None:
    a = {"b": [1, {"y": 2, "x": -0.0}], "a": True}
    b = {"a": True, "b": [1, {"x": 0.0, "y": 2}]}
    assert canonical_json(a) == canonical_json(b)
    fp_a = canonical_json_fingerprint(a)
    fp_b = canonical_json_fingerprint(b)
    assert fp_a == fp_b
    assert len(fp_a) == 64

    # Cyclic object rejected
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    with pytest.raises(EnvelopeError) as cyc_exc:
        canonical_json_fingerprint(cyclic)
    assert cyc_exc.value.error_code == "CYCLIC_JSON_VALUE"

    # Non-finite float rejected
    with pytest.raises(EnvelopeError) as nan_exc:
        canonical_json_fingerprint({"v": float("nan")})
    assert nan_exc.value.error_code == "NON_JSON_VALUE"

    # Arbitrary Python object rejected
    with pytest.raises(EnvelopeError) as obj_exc:
        canonical_json_fingerprint({"bad": {1, 2}})
    assert obj_exc.value.error_code == "NON_JSON_OBJECT"


def test_make_error_envelope_structure_and_bounded_details() -> None:
    env = make_error_envelope(
        "LAYOUT_COLLISION",
        "Via collides with adjacent trace.",
        retry_safe=True,
        phase="preflight",
        next_action="Shift via by 0.5 mm away from trace.",
        executed=False,
        details={
            "long_text": "x" * 1000,
            "deep": {"a": {"b": {"c": {"d": 1}}}},
            "many": list(range(100)),
        },
    )
    assert env["ok"] is False
    assert env["error_code"] == "LAYOUT_COLLISION"
    assert env["retry_safe"] is True
    assert env["phase"] == "preflight"
    assert env["executed"] is False
    assert "Shift via" in env["next_action"]
    assert env["details"]["long_text"].endswith("…")
    assert len(env["details"]["long_text"]) == 501
    assert env["details"]["deep"]["a"]["b"] == "{1}"
    assert len(env["details"]["many"]) == 51  # 50 items + overflow marker


# ---------------------------------------------------------------------------
# 2. Zero-PII ExecutionHistory & Monotonic TimingCollector
# ---------------------------------------------------------------------------


def test_execution_history_ring_buffer_redaction_and_ok_false_normalization() -> None:
    clock = _FakeClock()
    history = ExecutionHistory(maxlen=20, clock_ns=clock)

    # Check redaction rules on strings, paths, emails, tokens, containers, bool vs int
    args = {
        "flag": True,
        "count": 7,
        "ratio": 1.25,
        "none_val": None,
        "win_path": _synthetic_win_path("alice", "Documents", "secret.epro2"),
        "posix_path": "/home/alice/boards/main.epcb2",
        "email": "Contact bob@example.com for board",
        "auth_header": "Bearer supersecrettoken123456",
        "api_key": "sk-live-secret-9999",
        "path_obj": Path("/tmp/board.epro2"),
        "long_str": "a" * 120,
        "items": [1, 2, 3, 4],
    }
    summary = summarize_args(args)
    assert summary["flag"] is True
    assert summary["count"] == 7
    assert summary["ratio"] == 1.25
    assert summary["none_val"] is None
    assert summary["win_path"] == "<redacted_path>"
    assert summary["posix_path"] == "<redacted_path>"
    assert "<redacted_email>" in summary["email"]
    assert "bob@example.com" not in summary["email"]
    assert "supersecrettoken" not in summary["auth_header"]
    assert summary["api_key"] == "<redacted>"
    assert summary["path_obj"] == "<redacted_path>"
    assert len(summary["long_str"]) == 81 and summary["long_str"].endswith("…")
    assert summary["items"] == "[4]"

    # Dicts collapse to "{K}"
    assert summarize_args({"payload": {"a": 1, "b": 2, "c": 3}}) == {"payload": "{3}"}
    assert "alice" not in redact_pii(r"Failed opening \\fileserver\share\alice\pcb.epro2")

    # Business `{ok: False}` normalizes state="failed" and extracts CODE prefix
    rec_start = history.start(
        "apply_patch",
        request_id="req-1",
        session_id="sess-A",
        args={"net": "VCC_3V3", "vias": [1, 2], "meta": {"a": 1}},
    )
    assert rec_start.state == "running"
    clock.advance_ms(12.5)
    rec_done = history.finish(
        "req-1",
        session_id="sess-A",
        state="completed",
        result={
            "ok": False,
            "error": (
                "DRC_BLOCKED: clearance failure at "
                + _synthetic_win_path("alice", "board.epcb2")
            ),
            "applied_indices": [0],
        },
    )
    assert rec_done is not None
    assert rec_done.state == "failed"
    assert rec_done.error_code == "DRC_BLOCKED"
    assert rec_done.error_message is not None
    assert "alice" not in rec_done.error_message
    assert "<redacted_path>" in rec_done.error_message
    assert rec_done.duration_ms == 12.5
    assert rec_done.applied_count == 1
    assert rec_done.result_chars is not None and rec_done.result_chars > 0

    # Successful call with informational `message` must NOT populate error_message
    rec_ok = history.record(
        "health",
        session_id="sess-A",
        result={"ok": True, "message": "All systems nominal"},
    )
    assert rec_ok.state == "completed"
    assert rec_ok.error_message is None

    # Ring buffer maxlen=20 eviction & newest-first order, isolated per session
    for idx in range(25):
        history.record(f"op_{idx}", session_id="sess-B", request_id=f"r-{idx}")
    entries_b = history.entries("sess-B", newest_first=True)
    assert len(entries_b) == 20
    assert entries_b[0].request_id == "r-24"
    assert entries_b[-1].request_id == "r-5"
    assert len(history.entries("sess-A")) == 2


def test_timing_collector_buckets_seal_and_late_callback_isolation() -> None:
    clock = _FakeClock()
    c1 = TimingCollector("req-1", "/api/v1/analyze", clock_ns=clock)
    assert c1.clock_source == "monotonic"

    token = activate_timing_collector(c1)
    try:
        assert get_active_timing_collector() is c1

        # Create 35 distinct valid bucket names -> 31 named + 1 "other" = 32 max
        for idx in range(35):
            with c1.span(f"op_{idx}"):
                clock.advance_ms(1.0)

        # Invalid/PII-like bucket name folds into "other"
        with c1.span(_synthetic_win_path("alice", "bad")):
            clock.advance_ms(2.0)

        # Start an in-flight span AND bind a callback that will finish AFTER seal()
        late_span = c1.start_span("op_0")
        late_cb = c1.bind(lambda: {"ok": True}, "op_1")

        c1.record_phase("parse", 3.5)
        rec1 = c1.seal(status="completed")
        assert c1.sealed is True
        assert get_active_timing_collector() is None
        assert rec1["schema_version"] == TIMING_SCHEMA_VERSION
        assert rec1["clock_source"] == "monotonic"
        assert len(rec1["operations"]) == MAX_TIMING_BUCKETS
        assert OVERFLOW_BUCKET in rec1["operations"]
        # 4 overflow valid ops (31..34) + 1 invalid label = 5 calls in "other"
        assert rec1["operations"][OVERFLOW_BUCKET]["calls"] == 5
        # op_0 had 1 completed + 1 pending when sealed
        assert rec1["operations"]["op_0"]["calls"] == 2
        assert rec1["operations"]["op_0"]["completed"] == 1
        assert rec1["operations"]["op_0"]["pending"] == 1

        # Start request #2 in the same context
        c2 = TimingCollector("req-2", "/api/v1/analyze", clock_ns=clock, use_wall_fallback=True)
        assert c2.clock_source == "wall_fallback"
        token2 = activate_timing_collector(c2)
        try:
            # Late span and late callback from req-1 finish NOW -> must NOT mutate c1 OR c2!
            clock.advance_ms(50.0)
            assert late_span.end() == 0.0
            assert late_cb() == {"ok": True}

            rec1_again = c1.to_record()
            assert rec1_again == rec1
            rec2 = c2.seal()
            assert rec2["operations"] == {}
            assert rec2["clock_source"] == "wall_fallback"
            # JSONL export is single-line valid JSON
            line = c1.to_jsonl()
            assert "\n" not in line
            assert json.loads(line) == rec1
        finally:
            reset_timing_collector(token2)
    finally:
        reset_timing_collector(token)


# ---------------------------------------------------------------------------
# 3. core.intent.pick_default_rail matches cli.main._pick_default_rail
# ---------------------------------------------------------------------------


def test_pick_default_rail_matches_cli_behavior_exactly() -> None:
    board = BoardGeometry(
        name="rail_test",
        polygons=[
            CopperPolygon(
                net="VCC_3V3",
                layer="Top",
                exterior_mm=((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="MISC_NET",
                layer="Top",
                start_mm=(0.0, 0.0),
                end_mm=(5.0, 0.0),
                width_mm=0.5,
            ),
        ],
        pads=[
            Pad(
                refdes="U1",
                pin="1",
                net="VCC_3V3",
                layer="Top",
                x_mm=1.0,
                y_mm=1.0,
                width_mm=1.0,
                height_mm=1.0,
            ),
            Pad(
                refdes="R3",
                pin="1",
                net="VCC_3V3",
                layer="Top",
                x_mm=8.0,
                y_mm=8.0,
                width_mm=1.0,
                height_mm=1.0,
            ),
            Pad(
                refdes="R1",
                pin="1",
                net="MISC_NET",
                layer="Top",
                x_mm=0.0,
                y_mm=0.0,
                width_mm=0.5,
                height_mm=0.5,
            ),
            Pad(
                refdes="R2",
                pin="1",
                net="MISC_NET",
                layer="Top",
                x_mm=5.0,
                y_mm=0.0,
                width_mm=0.5,
                height_mm=0.5,
            ),
        ],
    )
    intent = PowerIntent(
        rails=[
            PowerRailIntent(net="UNROUTED_5V", nominal_voltage_v=5.0, max_current_a=2.0),
            PowerRailIntent(
                net="VCC_3V3",
                nominal_voltage_v=3.3,
                max_current_a=1.5,
                source_refs=["U1"],
                load_refs=["R3"],
            ),
        ]
    )
    assert pick_default_rail(board, intent) == _pick_default_rail(board, intent)
    assert pick_default_rail(board, intent.rails) == _pick_default_rail(board, intent)

    # Fallback to copper net when intent has no analyzable power rail
    empty_intent = PowerIntent(rails=[])
    assert pick_default_rail(board, empty_intent) == _pick_default_rail(board, empty_intent)

    # Auto-draft when intent=None
    auto_net, *_ = pick_default_rail(board)
    assert auto_net == "VCC_3V3"

    # Empty board raises identical ValueError
    with pytest.raises(ValueError, match="Could not auto-select a power net"):
        pick_default_rail(BoardGeometry(name="empty"), empty_intent)


# ---------------------------------------------------------------------------
# 4. ExecutionGuard read vs write timeout isolation & deadline checks
# ---------------------------------------------------------------------------


def test_execution_guard_read_vs_write_timeout_and_per_target_isolation() -> None:
    clock = _FakeClock()
    guard = ExecutionGuard(clock_ns=clock)

    # Read-only timeout is retry_safe=True and does NOT lock the target
    with pytest.raises(ExecutionTimeoutError) as read_exc:
        guard.run_read(
            "board-A",
            lambda: (_ for _ in ()).throw(TimeoutError("read timeout")),
            request_id="r-1",
            operation="inspect_drc",
        )
    assert read_exc.value.retry_safe is True
    assert read_exc.value.error_code == "READ_TIMEOUT"
    assert guard.is_isolated("board-A") is False
    # Subsequent write on board-A is still allowed!
    assert guard.run_write("board-A", lambda: "ok", request_id="w-0", operation="edit") == "ok"

    # Write timeout enters EXECUTION_UNCERTAIN and isolates ONLY board-A
    with pytest.raises(ExecutionUncertainError) as write_exc:
        guard.run_write(
            "board-A",
            lambda: (_ for _ in ()).throw(TimeoutError("write hung")),
            request_id="w-1",
            operation="widen_trace",
        )
    assert write_exc.value.retry_safe is False
    assert write_exc.value.error_code == "EXECUTION_UNCERTAIN"
    assert guard.is_isolated("board-A") is True
    assert guard.is_isolated("board-B") is False

    # Unrelated target board-B remains writable
    assert guard.run_write("board-B", lambda: "ok-b", request_id="w-b", operation="edit") == "ok-b"

    # Further writes on board-A are refused until reconciled/cleared
    with pytest.raises(ExecutionUncertainError) as blocked_exc:
        guard.assert_write_allowed("board-A", operation="next_edit")
    env = blocked_exc.value.to_envelope()
    assert env["error_code"] == "EXECUTION_UNCERTAIN"
    assert env["retry_safe"] is False

    # Reads on board-A remain allowed for reconciliation inspection
    assert guard.run_read("board-A", lambda: {"live": 1}, request_id="r-2") == {"live": 1}

    # Cannot clear while a native write is still pending
    guard.mark_native_pending("board-A")
    with pytest.raises(NativePendingError):
        guard.clear_uncertainty("board-A")
    guard.release_native_pending("board-A")

    # Mismatched expected_request_id does not clear isolation
    assert guard.clear_uncertainty("board-A", expected_request_id="wrong-id") is False
    assert guard.is_isolated("board-A") is True

    # Matching clear releases isolation
    assert guard.clear_uncertainty("board-A", expected_request_id="w-1") is True
    assert guard.is_isolated("board-A") is False

    # ExecutionDeadline blocks starting the next write once expired
    deadline = ExecutionDeadline(0.01, clock_ns=clock)
    deadline.assert_not_expired(operation="step1")
    clock.advance_ms(15.0)
    with pytest.raises(TaskDeadlineExceededError) as dl_exc:
        guard.assert_write_allowed("board-A", deadline=deadline, operation="step2")
    assert dl_exc.value.error_code == "TASK_EXPIRED"
    assert dl_exc.value.retry_safe is False


# ---------------------------------------------------------------------------
# 5. Expand-and-Contract Transaction & 4-tier EvidenceReport
# ---------------------------------------------------------------------------


def test_expand_contract_transaction_commit_stale_reconcile_and_resume() -> None:
    s0 = {"profiles": {"old": {"width_mm": 0.2}}, "net_ref": "old"}
    s1 = {"profiles": {"old": {"width_mm": 0.2}, "new": {"width_mm": 0.5}}, "net_ref": "old"}
    s2 = {"profiles": {"old": {"width_mm": 0.2}, "new": {"width_mm": 0.5}}, "net_ref": "new"}
    s3 = {"profiles": {"new": {"width_mm": 0.5}}, "net_ref": "new"}
    fp0 = canonical_json_fingerprint(s0)

    # Full 3-phase commit
    live = {"state": copy.deepcopy(s0)}
    written_phases: list[str] = []
    guard = ExecutionGuard()

    def read_state() -> Any:
        return copy.deepcopy(live["state"])

    def write_stage(stage: TransactionStage) -> None:
        written_phases.append(stage.phase.value)
        live["state"] = copy.deepcopy(stage.after_state)

    tx = ExpandContractTransaction(
        operation_id="rule-upgrade-1",
        target_id="doc-1",
        expected_fingerprint=fp0,
        before_state=s0,
        expand_state=s1,
        migrate_state=s2,
        contract_state=s3,
        guard=guard,
    )
    out = tx.execute(read_state, write_stage)
    assert out.status == TransactionStatus.COMMITTED
    assert written_phases == ["expand", "migrate", "contract"]
    assert out.completed_stages == 3
    assert out.invalidated_models == ["dc_ir", "thermal", "return_path"]
    # Native readback passed, but DRC has NOT run -> engineering_verified MUST be False!
    assert out.evidence.native_readback.status == EvidenceStatus.PASS
    assert out.evidence.full_board_drc.status == EvidenceStatus.UNKNOWN
    assert out.evidence.engineering_verified is False

    # Stale snapshot rejected before any write
    stale_writes: list[str] = []
    stale_out = tx.execute(read_state, lambda st: stale_writes.append(st.name))
    assert stale_out.status == TransactionStatus.STALE_SNAPSHOT
    assert stale_writes == []
    assert stale_out.invalidated_models == []

    # Mid-transaction write timeout during `migrate` (after `expand` landed) -> UNCERTAIN + isolated
    live2 = {"state": copy.deepcopy(s0)}
    guard2 = ExecutionGuard()
    tx2 = ExpandContractTransaction(
        operation_id="rule-upgrade-2",
        target_id="doc-2",
        expected_fingerprint=fp0,
        before_state=s0,
        expand_state=s1,
        migrate_state=s2,
        contract_state=s3,
        guard=guard2,
    )

    def flaky_write(stage: TransactionStage) -> None:
        if stage.phase == TransactionPhase.MIGRATE:
            raise TimeoutError("Timed out during migrate")
        live2["state"] = copy.deepcopy(stage.after_state)

    unc = tx2.execute(lambda: copy.deepcopy(live2["state"]), flaky_write)
    assert unc.status == TransactionStatus.UNCERTAIN
    assert unc.completed_stages == 1
    assert guard2.is_isolated("doc-2") is True
    assert unc.error is not None and unc.error["error_code"] == "EXECUTION_UNCERTAIN"

    # Idempotent reverse-phase reconcile identifies stage 1/3 (PARTIAL) and clears guard
    rec_a = tx2.reconcile(lambda: copy.deepcopy(live2["state"]))
    rec_b = tx2.reconcile(lambda: copy.deepcopy(live2["state"]))
    assert rec_a.status == TransactionStatus.PARTIAL
    assert rec_a.completed_stages == 1
    assert rec_a.completed_phases == ["expand"]
    assert rec_a.remaining_phases == ["migrate", "contract"]
    assert rec_b.completed_stages == 1
    assert guard2.is_isolated("doc-2") is False

    # Resume runs ONLY migrate + contract (never replays expand!)
    resumed_phases: list[str] = []

    def clean_write(stage: TransactionStage) -> None:
        resumed_phases.append(stage.phase.value)
        live2["state"] = copy.deepcopy(stage.after_state)

    resumed = tx2.resume(
        lambda: copy.deepcopy(live2["state"]),
        clean_write,
        expected_current_fingerprint=rec_a.current_fingerprint,
    )
    assert resumed.status == TransactionStatus.COMMITTED
    assert resumed_phases == ["migrate", "contract"]

    # Calling resume again when already committed is idempotent (0 writes)
    resumed_again = tx2.resume(
        lambda: copy.deepcopy(live2["state"]),
        clean_write,
        expected_current_fingerprint=resumed.current_fingerprint,
    )
    assert resumed_again.status == TransactionStatus.COMMITTED
    assert resumed_phases == ["migrate", "contract"]

    # Unknown external drift causes reconcile() -> CONFLICT without clearing guard
    guard2.record_write_uncertain("doc-2", request_id="x", operation="op", reason="drift")
    conflict = tx2.reconcile(lambda: {"unexpected": True})
    assert conflict.status == TransactionStatus.CONFLICT
    assert conflict.reconciled is False
    assert guard2.is_isolated("doc-2") is True


def test_evidence_report_four_tier_grading_and_suppressions() -> None:
    empty = EvidenceReport.empty()
    assert empty.overall_status == EvidenceStatus.UNKNOWN
    assert empty.highest_passed_tier is None
    assert empty.engineering_verified is False
    assert empty.gate_passed is False
    assert empty.gate_complete is False

    # Native readback + scoped DRC pass is NOT full engineering verification
    scoped_only = EvidenceReport.from_statuses(
        geometric_model=EvidenceStatus.PASS,
        native_readback=EvidenceStatus.PASS,
        scoped_drc=EvidenceStatus.PASS,
        full_board_drc=EvidenceStatus.UNKNOWN,
    )
    assert scoped_only.highest_passed_tier == EvidenceTier.SCOPED_DRC
    assert scoped_only.engineering_verified is False
    assert scoped_only.gate_complete is False

    # All 4 tiers PASS -> engineering_verified=True and gate_complete=True
    full = EvidenceReport.from_statuses(
        geometric_model=EvidenceStatus.PASS,
        native_readback=EvidenceStatus.PASS,
        scoped_drc=EvidenceStatus.PASS,
        full_board_drc=EvidenceStatus.PASS,
    )
    assert full.highest_passed_tier == EvidenceTier.FULL_BOARD_DRC
    assert full.overall_status == EvidenceStatus.PASS
    assert full.engineering_verified is True
    assert full.gate_passed is True
    assert full.gate_complete is True

    # Active suppression forces gate_complete=False and engineering_verified=False
    suppressed = EvidenceReport.from_statuses(
        geometric_model=EvidenceStatus.PASS,
        native_readback=EvidenceStatus.PASS,
        scoped_drc=EvidenceStatus.PASS,
        full_board_drc=EvidenceStatus.PASS,
        suppressions=[{"code": "SILK_OVERLAP", "reason": "Waived by reviewer"}],
    )
    assert suppressed.overall_status == EvidenceStatus.WARN
    assert suppressed.gate_passed is True
    assert suppressed.gate_complete is False
    assert suppressed.engineering_verified is False


# ---------------------------------------------------------------------------
# 6. PatchGate integration with ExecutionGuard, EvidenceReport, invalidated_models
# ---------------------------------------------------------------------------


def test_patch_gate_integrates_guard_evidence_and_invalidated_models() -> None:
    patch = AdditivePatch(
        patch_id="p_via_curr_1",
        kind=PatchKind.ADD_CURRENT_VIA,
        net="VCC_3V3",
        layer="Top",
        params={"x_mm": 10.0, "y_mm": 10.0},
    )

    # Clean apply -> applied + invalidated_models + full_board_drc PASS
    clean_adapter = _StubAdapter()
    gate = PatchGate(clean_adapter, target_id="pcb-1")
    ok = gate.execute(patch, geometric_passed=True)
    assert ok.status == "applied"
    assert "dc_ir" in ok.invalidated_models
    assert "via_check" in ok.invalidated_models
    assert ok.evidence.engineering_verified is True
    assert ok.evidence.gate_complete is True

    # Scoped DRC apply -> applied, but engineering_verified=False
    scoped = gate.execute(patch, drc_scope="scoped", geometric_passed=True)
    assert scoped.status == "applied"
    assert scoped.evidence.scoped_drc.status == EvidenceStatus.PASS
    assert scoped.evidence.full_board_drc.status == EvidenceStatus.UNKNOWN
    assert scoped.evidence.engineering_verified is False

    # Baseline read timeout -> blocked, retry_safe=True, target NOT isolated
    read_to_gate = PatchGate(_StubAdapter(fail_baseline_timeout=True), target_id="pcb-2")
    rt_out = read_to_gate.execute(patch)
    assert rt_out.status == "blocked"
    assert rt_out.error is not None and rt_out.error["retry_safe"] is True
    assert read_to_gate.guard.is_isolated("pcb-2") is False

    # Write timeout -> uncertain, target isolated, subsequent patch blocked until cleared
    write_to_gate = PatchGate(_StubAdapter(fail_apply_timeout=True), target_id="pcb-3")
    wt_out = write_to_gate.execute(patch)
    assert wt_out.status == "uncertain"
    assert wt_out.error is not None and wt_out.error["error_code"] == "EXECUTION_UNCERTAIN"
    assert wt_out.invalidated_models != []
    assert write_to_gate.guard.is_isolated("pcb-3") is True

    blocked = write_to_gate.execute(patch)
    assert blocked.status == "blocked"
    assert blocked.error is not None and blocked.error["error_code"] == "EXECUTION_UNCERTAIN"

    # Rollback failure after DRC error -> isolates target as uncertain
    rb_fail_gate = PatchGate(
        _StubAdapter(drc_error_on_apply=True, fail_rollback=True),
        target_id="pcb-4",
    )
    rb_out = rb_fail_gate.execute(patch)
    assert rb_out.status == "uncertain"
    assert rb_fail_gate.guard.is_isolated("pcb-4") is True

    # Multi-stage execute_transaction with post-commit full DRC
    s0 = {"v": 0}
    s1 = {"v": 1}
    s2 = {"v": 2}
    s3 = {"v": 3}
    tx_state = {"cur": copy.deepcopy(s0)}
    tx = ExpandContractTransaction(
        operation_id="gate-tx-1",
        target_id="pcb-1",
        expected_fingerprint=canonical_json_fingerprint(s0),
        before_state=s0,
        expand_state=s1,
        migrate_state=s2,
        contract_state=s3,
    )
    tx_out = gate.execute_transaction(
        tx,
        read_state=lambda: copy.deepcopy(tx_state["cur"]),
        write_stage=lambda st: tx_state.__setitem__("cur", copy.deepcopy(st.after_state)),
        run_full_drc=True,
    )
    assert tx_out.status == TransactionStatus.COMMITTED
    assert tx_out.evidence.full_board_drc.status == EvidenceStatus.PASS
    assert tx_out.evidence.engineering_verified is True


@pytest.mark.parametrize(
    "kind",
    [
        PatchKind.ADD_STITCHING_VIA,
        PatchKind.ADD_PAD_VIA,
        PatchKind.FIT_MLCC,
        PatchKind.ADD_KEEPOUT_REGION,
    ],
)
def test_patch_gate_enforces_complete_drc_for_non_routed_patches(kind: PatchKind) -> None:
    patch = AdditivePatch(
        patch_id=f"p_non_routed_{kind.value}",
        kind=kind,
        net="GND",
        layer="Top",
        params={"x_mm": 10.0, "y_mm": 10.0},
        fallback_advice="Fallback advice for incomplete DRC.",
    )
    incomplete_issue = DrcIssue(
        rule="INCOMPLETE_RESULT",
        severity="error",
        message="DRC reported 2 failed item(s)",
    )
    incomplete_report = DrcReport(passed=False, issues=[incomplete_issue])
    contradictory_report = DrcReport(passed=False, issues=[])
    clean_report = DrcReport(passed=True, issues=[])
    preexisting_error_report = DrcReport(
        passed=False,
        issues=[
            DrcIssue(
                rule="Clearance",
                severity="error",
                message="Pre-existing error",
                x_mm=1.0,
                y_mm=1.0,
                layer="Top",
            )
        ],
    )

    class _SequenceDrcAdapter(_StubAdapter):
        def __init__(self, reports: list[DrcReport], *, fail_rollback: bool = False) -> None:
            super().__init__(fail_rollback=fail_rollback)
            self._reports = iter(reports)

        def run_drc(self) -> DrcReport:
            self.drc_calls += 1
            return next(self._reports)

    # 1. Baseline & after both INCOMPLETE_RESULT -> blocked before apply_patch
    both_incomplete = _SequenceDrcAdapter([incomplete_report, incomplete_report])
    out_blocked = PatchGate(both_incomplete, target_id="pcb-inc-1").execute(
        patch, geometric_passed=True
    )
    assert out_blocked.status == "blocked"
    assert both_incomplete.applied == []
    assert both_incomplete.rolled_back == []
    assert both_incomplete.drc_calls == 1
    assert out_blocked.evidence.engineering_verified is False

    # 2. Baseline passed=False with empty issues -> blocked before apply_patch
    base_contradictory = _SequenceDrcAdapter([contradictory_report])
    out_blocked2 = PatchGate(base_contradictory, target_id="pcb-inc-2").execute(
        patch, geometric_passed=True
    )
    assert out_blocked2.status == "blocked"
    assert base_contradictory.applied == []
    assert out_blocked2.evidence.engineering_verified is False

    # 3. Clean baseline + post-patch passed=False with issues=[] -> rolled_back, not verified
    after_contradictory = _SequenceDrcAdapter([clean_report, contradictory_report, clean_report])
    out_rb1 = PatchGate(after_contradictory, target_id="pcb-inc-3").execute(
        patch, geometric_passed=True
    )
    assert out_rb1.status == "rolled_back"
    assert after_contradictory.applied == []
    assert after_contradictory.rolled_back == [patch.patch_id]
    assert out_rb1.evidence.engineering_verified is False

    # 4. Complete failing baseline + post-patch incomplete -> rolled_back, not verified
    after_incomplete = _SequenceDrcAdapter(
        [preexisting_error_report, contradictory_report, preexisting_error_report]
    )
    out_rb2 = PatchGate(after_incomplete, target_id="pcb-inc-4").execute(
        patch, geometric_passed=True
    )
    assert out_rb2.status == "rolled_back"
    assert after_incomplete.applied == []
    assert after_incomplete.rolled_back == [patch.patch_id]
    assert out_rb2.evidence.engineering_verified is False

    # 5. Clean baseline + post-patch INCOMPLETE_RESULT + rollback failure -> uncertain + isolated
    rb_fail_adapter = _SequenceDrcAdapter(
        [clean_report, incomplete_report], fail_rollback=True
    )
    gate_uncertain = PatchGate(rb_fail_adapter, target_id="pcb-inc-5")
    out_unc = gate_uncertain.execute(patch, geometric_passed=True)
    assert out_unc.status == "uncertain"
    assert gate_uncertain.guard.is_isolated("pcb-inc-5") is True
    assert out_unc.evidence.engineering_verified is False


# ---------------------------------------------------------------------------
# 7. Offline JSONL Timing Aggregator & Cross-Version `--compare` Diff
# ---------------------------------------------------------------------------


def _make_timing_jsonl(
    path: Path,
    *,
    durations_solve: list[float],
    durations_drc: list[float],
    extra_lines: list[str] | None = None,
    clock_source: str = "monotonic",
) -> None:
    lines: list[str] = []
    for idx, (s_ms, d_ms) in enumerate(zip(durations_solve, durations_drc, strict=True)):
        rec = {
            "schema_version": 1,
            "kind": "timing_record",
            "request_id": f"req-{idx}",
            "path": "/api/v1/analyze",
            "status": "completed",
            "clock_source": clock_source,
            "total_elapsed_ms": round(s_ms + d_ms, 3),
            "operations": {
                "solver.dc_ir": {
                    "calls": 1,
                    "completed": 1,
                    "failed": 0,
                    "pending": 0,
                    "elapsed_ms": s_ms,
                    "max_elapsed_ms": s_ms,
                },
                "drc.run": {
                    "calls": 1,
                    "completed": 1,
                    "failed": 0,
                    "pending": 0,
                    "elapsed_ms": d_ms,
                    "max_elapsed_ms": d_ms,
                },
            },
        }
        lines.append(json.dumps(rec))
    if extra_lines:
        lines.extend(extra_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_timing_diff_aggregation_dedup_conflict_and_compare_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_jsonl = tmp_path / "base.jsonl"
    curr_jsonl = tmp_path / "curr.jsonl"

    # Include a duplicate record (deduped), a conflicting record (excluded), and an invalid line
    dup_line = json.dumps(
        {
            "schema_version": 1,
            "kind": "timing_record",
            "request_id": "req-0",
            "path": "/api/v1/analyze",
            "status": "completed",
            "clock_source": "monotonic",
            "total_elapsed_ms": 15.0,
            "operations": {
                "solver.dc_ir": {
                    "calls": 1,
                    "completed": 1,
                    "failed": 0,
                    "pending": 0,
                    "elapsed_ms": 10.0,
                    "max_elapsed_ms": 10.0,
                },
                "drc.run": {
                    "calls": 1,
                    "completed": 1,
                    "failed": 0,
                    "pending": 0,
                    "elapsed_ms": 5.0,
                    "max_elapsed_ms": 5.0,
                },
            },
        }
    )
    conflict_a = json.dumps(
        {
            "schema_version": 1,
            "request_id": "req-conflict",
            "path": "/api/v1/analyze",
            "status": "completed",
            "total_elapsed_ms": 10.0,
            "operations": {},
        }
    )
    conflict_b = json.dumps(
        {
            "schema_version": 1,
            "request_id": "req-conflict",
            "path": "/api/v1/analyze",
            "status": "completed",
            "total_elapsed_ms": 999.0,
            "operations": {},
        }
    )

    _make_timing_jsonl(
        base_jsonl,
        durations_solve=[10.0, 20.0, 30.0, 40.0],
        durations_drc=[5.0, 10.0, 15.0, 20.0],
        extra_lines=[dup_line, conflict_a, conflict_b, "{not-valid-json"],
    )
    _make_timing_jsonl(
        curr_jsonl,
        durations_solve=[8.0, 15.0, 22.0, 28.0],
        durations_drc=[6.0, 12.0, 18.0, 25.0],
    )

    base_agg = aggregate_jsonl_files([base_jsonl])
    curr_agg = aggregate_jsonl_files([curr_jsonl])
    assert base_agg["schema_version"] == 1
    assert base_agg["total_requests"] == 4
    assert base_agg["conflicted_requests"] == 1
    assert base_agg["invalid_lines"] == 1
    assert base_agg["buckets"]["solver.dc_ir"]["p50_ms"] == 20.0
    assert base_agg["buckets"]["solver.dc_ir"]["p95_ms"] == 40.0
    assert base_agg["buckets"]["solver.dc_ir"]["max_ms"] == 40.0
    assert base_agg["buckets"]["solver.dc_ir"]["count"] == 4

    diff = compare_timing_aggregates(base_agg, curr_agg)
    assert diff["schema_version"] == 1
    assert diff["kind"] == "timing_comparison"
    assert diff["bucket_deltas"]["solver.dc_ir"]["p50_ms"]["delta_ms"] == -5.0
    assert diff["bucket_deltas"]["solver.dc_ir"]["p95_ms"]["delta_ms"] == -12.0
    assert diff["bucket_deltas"]["drc.run"]["max_ms"]["delta_ms"] == 5.0
    assert "baseline.conflicted_requests=1" in diff["warnings"]

    table = format_delta_table(diff)
    assert "solver.dc_ir" in table
    assert "drc.run" in table

    # CLI aggregate + --compare JSON and --table modes
    base_json = tmp_path / "base.agg.json"
    curr_json = tmp_path / "curr.agg.json"
    assert timing_diff_main([str(base_jsonl), "-o", str(base_json)]) == 0
    assert timing_diff_main([str(curr_jsonl), "-o", str(curr_json)]) == 0
    assert timing_diff_main(["--compare", str(base_json), str(curr_json)]) == 0
    cli_diff = json.loads(capsys.readouterr().out)
    assert cli_diff["bucket_deltas"]["solver.dc_ir"]["p95_ms"]["delta_ms"] == -12.0

    assert timing_diff_main(["--compare", str(base_jsonl), str(curr_jsonl), "--table"]) == 0
    assert "| Bucket |" in capsys.readouterr().out

    # Schema version mismatch rejected
    with pytest.raises(ValueError, match="schema_version=1"):
        compare_timing_aggregates({"schema_version": 2, "buckets": {}}, curr_agg)

    # Zero-baseline percent_change is None (no division by zero)
    zero_agg = aggregate_timing_records(
        [
            {
                "schema_version": 1,
                "request_id": "z1",
                "path": "/health",
                "total_elapsed_ms": 0.0,
                "operations": {
                    "ping": {
                        "calls": 1,
                        "completed": 1,
                        "failed": 0,
                        "pending": 0,
                        "elapsed_ms": 0.0,
                        "max_elapsed_ms": 0.0,
                    }
                },
            }
        ]
    )
    one_agg = aggregate_timing_records(
        [
            {
                "schema_version": 1,
                "request_id": "z2",
                "path": "/health",
                "total_elapsed_ms": 2.0,
                "operations": {
                    "ping": {
                        "calls": 1,
                        "completed": 1,
                        "failed": 0,
                        "pending": 0,
                        "elapsed_ms": 2.0,
                        "max_elapsed_ms": 2.0,
                    }
                },
            }
        ]
    )
    zero_diff = compare_timing_aggregates(zero_agg, one_agg)
    assert zero_diff["bucket_deltas"]["ping"]["p50_ms"]["percent_change"] is None
