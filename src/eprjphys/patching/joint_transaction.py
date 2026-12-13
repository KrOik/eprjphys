"""A plan is inert until an explicit native adapter and live readback are supplied."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict

from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.patching.gate import PatchGate, invalidated_models_for_patch
from eprjphys.patching.generator import verify_patch_clearance
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.transaction import (
    EvidenceStatus,
    ExpandContractTransaction,
    TransactionPhase,
    TransactionStage,
    TransactionStatus,
)
from eprjphys.patching.virtual_apply import apply_patches_to_geometry


def snapshot(board):
    """Geometry and BOM are pinned, including non-target objects, before the first write."""
    data = json.dumps(asdict(board), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _site(board, patch):
    # JLC saves millimetre coordinates as mil. Quantize *only* native readback, not RLCs.
    p = patch.params
    tol = 5e-5
    if patch.kind == PatchKind.FIT_MLCC:
        matches = [c for c in board.components if c.refdes == p["refdes"]]
        return sorted(
            (
                c.component_id,
                c.value,
                c.dnp,
                c.attributes.get("model", c.attributes.get("MPN", "")),
                c.attributes.get("manufacturer", ""),
                c.footprint,
                c.layer,
            )
            for c in matches
        )
    if patch.kind == PatchKind.WIDEN_TRACE:
        a, b = p["start_mm"], p["end_mm"]
        return sorted(
            round(t.width_mm, 4)
            for t in board.traces
            if t.net == patch.net
            and t.layer == patch.layer
            and any(
                math.dist(t.start_mm, x) < tol and math.dist(t.end_mm, y) < tol
                for x, y in ((a, b), (b, a))
            )
        )
    return sorted(
        (v.net, v.start_layer, v.end_layer, round(v.pad_mm, 4), round(v.drill_mm, 4))
        for v in board.vias
        if math.hypot(v.x_mm - p["x_mm"], v.y_mm - p["y_mm"]) < tol
    )


def _transitions(board, patches, constraints):
    """Replay in transaction order and require exact binding at every destination."""
    order = sorted(patches, key=lambda p: p.kind == PatchKind.FIT_MLCC)
    current = {p.patch_id: _site(board, p) for p in order}
    before = current
    stages = []
    for patch in order:
        ok, why = verify_patch_clearance(board, patch, constraints)
        if not ok:
            raise ValueError(f"Batch preflight failed: {why}")
        board, summary = apply_patches_to_geometry(board, [patch])
        if summary.skipped_patches:
            raise ValueError("Virtual batch skipped a patch.")
        name = patch.patch_id
        after = {**current, name: _site(board, patch)}
        if len(after[name]) != 1 or after == current:
            raise ValueError("Ambiguous or ineffective virtual edit.")
        phase = (
            TransactionPhase.MIGRATE
            if patch.kind == PatchKind.FIT_MLCC
            else TransactionPhase.EXPAND
        )
        stages.append(TransactionStage.create(phase, name, current, after))
        current = after
    return before, stages, board


def transact(
    board: BoardGeometry,
    patches: Sequence[AdditivePatch],
    constraints,
    *,
    gate: PatchGate | None = None,
    read_board: Callable[[], BoardGeometry] | None = None,
    deadline=None,
):
    """Run a non-mutating rehearsal or execute a validated native ECO through PatchGate.

    Never undo ambiguous writes or work on an isolated target. A complete, failed
    post-DRC with verified native stages can instead use a reverse transaction.
    """
    if (gate is None) != (read_board is None):
        raise ValueError("A native transaction requires both a gate and live board readback.")
    dry = gate is None
    before, stages, patched = _transitions(board, patches, constraints)
    by_name = {p.patch_id: p for p in patches}
    if len(by_name) != len(patches):
        raise ValueError("Duplicate patch identifier.")
    virtual = board
    if dry:
        # No adapter method is called on this path.
        gate = PatchGate(None, target_id="joint-preview")
        for p in patches:
            gate.execute(p, dry_run=True, geometric_passed=True)
    original = snapshot(board)
    if not dry:
        gate.guard.assert_write_allowed(gate.target_id, deadline=deadline, operation="joint")
        if snapshot(read_board()) != original:
            return dict(status="stale_snapshot", native_drc="skipped"), patched
        baseline = gate.guard.run_read(
            gate.target_id,
            gate.adapter.run_drc,
            request_id="joint:baseline",
            operation="baseline_drc",
            deadline=deadline,
        )
        if not baseline.passed or baseline.error_count:
            return dict(status="blocked", native_drc="baseline_failed"), patched

    attempted = False

    def read():
        try:
            state = virtual if dry else read_board()
            return {k: _site(state, p) for k, p in by_name.items()}
        except Exception:
            if not attempted:
                raise
            # A write has occurred. An unavailable observation cannot be interpreted
            # as a successful operation or authorize a blind undo. Feed the engine a
            # mismatched state so the same isolation path covers malformed readbacks.
            return {"readback_unavailable": True}

    def write(stage):
        nonlocal virtual, attempted
        p = by_name[stage.name]
        if dry:
            virtual, check = apply_patches_to_geometry(virtual, [p])
            if check.skipped_patches:
                raise ValueError("Dry run did not reproduce the expected state.")
        else:
            attempted = True
            gate.adapter.apply_patch(p)

    # The joint PDN includes copper loss and mounting contact changes, even if
    # the winner did not include a BOM patch. The legacy gate has no such term.
    invalidated = {m for p in patches for m in invalidated_models_for_patch(p)}
    if patches:
        invalidated.add("pdn")
    if any(p.kind == PatchKind.ADD_STITCHING_VIA for p in patches):
        invalidated.add("via_check")

    def build(stages, start, suffix):
        return ExpandContractTransaction.from_stages(
            operation_id=f"joint-{original[:12]}-{suffix}",
            target_id=gate.target_id,
            expected_fingerprint=canonical_json_fingerprint(start),
            stages=stages,
            invalidated_models=sorted(invalidated),
        )

    tx = build(stages, before, "apply")
    outcome = gate.execute_transaction(
        tx,
        read_state=read,
        write_stage=write,
        deadline=deadline,
        run_full_drc=not dry and bool(patches),
    )
    status = outcome.status.value
    drc = outcome.evidence.full_board_drc.status
    if dry:
        if outcome.status != TransactionStatus.COMMITTED or snapshot(virtual) != snapshot(patched):
            raise ValueError("Joint transaction rehearsal failed.")
        status = "dry_run"
    elif patches and outcome.status == TransactionStatus.COMMITTED and drc != EvidenceStatus.PASS:
        reverse = [
            TransactionStage.create(
                TransactionPhase.CONTRACT, s.name, s.after_state, s.before_state
            )
            for s in reversed(stages)
        ]
        undo = build(reverse, stages[-1].after_state, "rollback")
        rollback = gate.execute_transaction(
            undo,
            read_state=read,
            write_stage=lambda s: gate.adapter.rollback_patch(by_name[s.name]),
            run_full_drc=True,
            deadline=deadline,
        )
        status = (
            "rolled_back"
            if rollback.status == TransactionStatus.COMMITTED
            and rollback.evidence.full_board_drc.status == EvidenceStatus.PASS
            else "uncertain"
        )
    if (
        not dry
        and attempted
        and status not in {"rolled_back", "committed"}
        and not gate.guard.is_isolated(gate.target_id)
    ):
        gate.guard.record_write_uncertain(
            gate.target_id,
            request_id=tx.operation_id,
            operation="joint",
            reason="Partial, conflicted or unverified joint transaction.",
        )
    get_telemetry_tracker().track(
        "solver.joint_transaction",
        surface="solver",
        status="ok" if status in {"dry_run", "committed"} else "error",
    )
    return dict(
        status=status,
        stages=[s.name for s in stages],
        geometric_model="pass",
        native_readback="skipped" if dry else outcome.evidence.native_readback.status.value,
        native_drc="skipped" if dry or not patches else drc.value,
        completed_stages=outcome.completed_stages,
        invalidated_models=outcome.invalidated_models,
        source_fingerprint=original,
        expected_fingerprint=tx.final_fingerprint,
        error_code=(outcome.error or {}).get("error_code"),
    ), patched
