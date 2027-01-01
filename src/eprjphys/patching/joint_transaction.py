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
from eprjphys.patching.drc import complete_drc
from eprjphys.patching.gate import PatchGate, invalidated_models_for_patch
from eprjphys.patching.generator import verify_patch_clearance
from eprjphys.patching.line_edits import fill_polygons, is_line_plan, line_edits, same_line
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
    if is_line_plan(patch):
        # Use a canonical ledger index, not rounded absolute coordinates:
        # a missing bevel, fill, extra line or changed width must fail readback.
        targets = [t for pair in line_edits(patch) for t in pair if t is not None]
        line_hits = sorted(
            ("line", i, line.editable)
            for i, target in enumerate(targets)
            for line in board.traces
            if same_line(target, line)
        )
        fills = fill_polygons(patch)
        fill_hits = []
        if fills:
            from shapely.geometry import Polygon

            board_polys = [
                (p.net, p.layer, Polygon(p.exterior_mm))
                for p in board.polygons
                if len(p.exterior_mm) >= 3
            ]
            for i, target_fill in enumerate(fills):
                t_poly = Polygon(target_fill.exterior_mm)
                for p_net, p_layer, b_poly in board_polys:
                    if (
                        p_net == target_fill.net
                        and p_layer == target_fill.layer
                        and b_poly.is_valid
                        and t_poly.is_valid
                        and t_poly.symmetric_difference(b_poly).area <= 1e-4
                    ):
                        fill_hits.append(("fill", i, True))
        return sorted(line_hits + fill_hits)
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
    if patch.kind == PatchKind.ADD_PAD_VIA:
        via_hits = [
            ("via", v.net, v.start_layer, v.end_layer, round(v.pad_mm, 4), round(v.drill_mm, 4))
            for v in board.vias
            if math.hypot(v.x_mm - p["x_mm"], v.y_mm - p["y_mm"]) < tol
        ]
        pts = p.get("stub_points_mm") or ()
        stub_layer = p.get("stub_layer")
        stub_hits = [
            ("stub", i, t.net, t.layer, round(t.width_mm, 4))
            for i, (a, b) in enumerate(zip(pts[:-1], pts[1:], strict=True))
            for t in board.traces
            if t.net == patch.net
            and t.layer == stub_layer
            and any(
                math.dist(t.start_mm, x) < tol and math.dist(t.end_mm, y) < tol
                for x, y in ((a, b), (b, a))
            )
        ]
        return sorted(via_hits + stub_hits)
    return sorted(
        (v.net, v.start_layer, v.end_layer, round(v.pad_mm, 4), round(v.drill_mm, 4))
        for v in board.vias
        if math.hypot(v.x_mm - p["x_mm"], v.y_mm - p["y_mm"]) < tol
    )


def _is_target_trace(trace, patch: AdditivePatch, tol: float = 5e-5) -> bool:
    p = patch.params
    if is_line_plan(patch):
        targets = [t for pair in line_edits(patch) for t in pair if t is not None]
        return any(same_line(target, trace) for target in targets)
    if patch.kind == PatchKind.WIDEN_TRACE:
        a, b = p["start_mm"], p["end_mm"]
        return (
            trace.net == patch.net
            and trace.layer == patch.layer
            and any(
                math.dist(trace.start_mm, x) < tol and math.dist(trace.end_mm, y) < tol
                for x, y in ((a, b), (b, a))
            )
        )
    if patch.kind == PatchKind.ADD_PAD_VIA:
        pts = p.get("stub_points_mm") or ()
        return (
            trace.net == patch.net
            and trace.layer == p.get("stub_layer")
            and any(
                math.dist(trace.start_mm, x) < tol and math.dist(trace.end_mm, y) < tol
                for a, b in zip(pts[:-1], pts[1:], strict=True)
                for x, y in ((a, b), (b, a))
            )
        )
    return False


def _is_target_via(via, patch: AdditivePatch, tol: float = 5e-5) -> bool:
    if patch.kind in {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
        PatchKind.ADD_PAD_VIA,
    }:
        p = patch.params
        return math.hypot(via.x_mm - p["x_mm"], via.y_mm - p["y_mm"]) < tol
    return False


def _non_target_fingerprint(board: BoardGeometry, patches: Sequence[AdditivePatch]) -> str:
    """Canonical digest of all board objects outside the patch target set."""
    target_refdes = {p.params["refdes"] for p in patches if p.kind == PatchKind.FIT_MLCC}
    payload = {
        "stackup": [asdict(s) for s in board.stackup],
        "outline": asdict(board.outline) if board.outline is not None else None,
        "design_rules": asdict(board.design_rules) if board.design_rules is not None else None,
        "nets": {k: asdict(v) for k, v in board.nets.items()},
        "pads": [asdict(pad) for pad in board.pads],
        "keepouts": [asdict(ko) for ko in board.keepouts],
        "components": [asdict(c) for c in board.components if c.refdes not in target_refdes],
        "traces": [
            asdict(t)
            for t in board.traces
            if not any(_is_target_trace(t, patch) for patch in patches)
        ],
        "vias": [
            asdict(v) for v in board.vias if not any(_is_target_via(v, patch) for patch in patches)
        ],
    }
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _transitions(board, patches, constraints):
    """Replay in transaction order and require exact binding at every destination."""
    # Undo legacy groups before explicit LINE inverses can enter the native undo stack.
    order = sorted(patches, key=lambda p: (not is_line_plan(p), p.kind == PatchKind.FIT_MLCC))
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
        if is_line_plan(patch):
            count = len(line_edits(patch)) + len(fill_polygons(patch))
        elif patch.kind == PatchKind.ADD_PAD_VIA:
            pts = patch.params.get("stub_points_mm") or ()
            count = 1 + max(0, len(pts) - 1)
        else:
            count = 1
        if len(after[name]) != count or after == current:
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
    baseline = None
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
        if not baseline.passed or not complete_drc(baseline):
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
        drc_baseline=baseline,
    )
    status = outcome.status.value
    drc = outcome.evidence.full_board_drc.status
    readback_status = "skipped" if dry else outcome.evidence.native_readback.status.value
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
            drc_baseline=baseline,
            restoring=True,
            deadline=deadline,
        )
        restored = False
        if (
            rollback.status == TransactionStatus.COMMITTED
            and rollback.evidence.full_board_drc.status == EvidenceStatus.PASS
        ):
            try:
                restored = snapshot(read_board()) == original
            except Exception:
                restored = False
        status = "rolled_back" if restored else "uncertain"
    elif patches and outcome.status == TransactionStatus.COMMITTED and drc == EvidenceStatus.PASS:
        intact = False
        try:
            live = read_board()
            intact = snapshot(live) == snapshot(patched) or (
                _non_target_fingerprint(live, patches) == _non_target_fingerprint(board, patches)
            )
        except Exception:
            intact = False
        if not intact:
            status = "uncertain"
            readback_status = EvidenceStatus.FAIL.value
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
        native_readback=readback_status,
        native_drc="skipped" if dry or not patches else drc.value,
        completed_stages=outcome.completed_stages,
        invalidated_models=outcome.invalidated_models,
        source_fingerprint=original,
        expected_fingerprint=tx.final_fingerprint,
        error_code=(outcome.error or {}).get("error_code"),
    ), patched
