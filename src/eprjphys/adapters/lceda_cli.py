"""Real JLC EDA Pro (lceda-pro 4.1.126+) CLI client and transactional DRC-gated adapter.

Empirically verified against JLCEDA Pro 4.1.126 (`lceda-pro.exe`).
Types/diagnostics, environment/DRC parsing, JS patch builders, and subprocess client
live in sibling `lceda_cli_*` modules; all symbols stay importable from here.
"""

from __future__ import annotations

import contextlib
import json
import math
import os  # noqa: F401 - kept at module scope for test monkeypatching of os.replace
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from time import sleep
from typing import Any

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli_client import (  # noqa: F401
    _HELP_VERSION_RE,
    _INLINE_CODE_MAX_CHARS,
    LcedaCliClient,
)
from eprjphys.adapters.lceda_cli_env import (  # noqa: F401
    _BOTTOM_LAYER_ALIASES,
    _COLD_BRIDGE_ERROR_TOKENS,
    _TOP_LAYER_ALIASES,
    _is_cold_bridge_error,
    _is_doctor_connected,
    _layer_id_from_name,
    _mm_to_mil,
    _normalize_layer_label,
    _parse_drc_result_payload,
    _parse_json_envelope,
    _standard_lceda_install_candidates,
    capture_snapshot,
    compute_sha256,
    get_isolated_lceda_cwd,
    resolve_lceda_cli_executable,
    restore_snapshot,
)
from eprjphys.adapters.lceda_cli_scripts import (
    _CREATE_VIA,
    _build_patch_invoke_script,
    _culprit,
    _pcb_uuid,
    _saved_stub_is_connected,
)
from eprjphys.adapters.lceda_cli_types import (
    ISOLATED_CWD_DIRNAME,
    LCEDA_API_METHODS,
    LCEDA_CLI_ENV_VARS,
    LCEDA_TESTED_VERSION,
    POUR_EMPTY_FILL_CODE,
    CommandRunner,
    FileSnapshot,
    FormatProblem,
    FormatValidationResult,
    ImportChangesDiagnosis,
    LcedaCliCrashError,
    LcedaCliError,
    LcedaCliTimeoutError,
    LcedaResponse,
    LcedaValidationError,
    PourRebuildResult,
    ProcessSpawner,
    SessionInfo,
    TransactionalPatchResult,
    _format_problem_sort_key,
    _track_lceda_telemetry,
    diagnose_import_changes_result,
)
from eprjphys.adapters.native_lines import (
    LINE_SCRIPT,
    require_inverse,
    require_lines,
    undo_args,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import dumps_canonical, sanitize_error_text
from eprjphys.patching.drc import complete_drc, diff_drc_reports, same_drc
from eprjphys.patching.drc import drc_issue_identity as drc_issue_identity
from eprjphys.patching.line_edits import is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled

_ACTIVATE_PCB_SCRIPT = """
const editor = eda.dmt_EditorControl;
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) return false;
let uuid = __CLI__.args.uuid;
if (!uuid && pcbs.length===1) uuid=pcbs[0].uuid;
if (!uuid) throw new Error('Cannot identify the selected PCB document');
if (!pcbs.some(b=>b.uuid===uuid)) return false;
const tab = await editor.openDocument(uuid);
if (!await editor.waitForDocumentReady(tab || uuid,30000)) return false;
const active = await eda.dmt_Pcb.getCurrentPcbInfo();
return Boolean(active && active.uuid === uuid);
"""

_BATCH_VIA_TAIL_SCRIPT = """;
const started = await eda.pcb_Document.beginCommandGroup("EprjPhys Stitch");
const groupId = started && typeof started === 'object' ? started.groupId : started;
if (groupId == null || groupId === false || groupId === '') throw new Error("No command group");
try {
  const missingStubs = [];
  for (let i=0; i<batch.length; i++) {
    try {
      await createVia(batch[i]);
    } catch (err) {
      if (err.message !== "Stub readback failed") throw err;
      missingStubs.push(i);
    }
  }
  return {groupId, missingStubs};
} catch(err) {
  await eda.pcb_Document.rollbackCommandGroup(groupId);
  throw err;
}
"""


@dataclass
class _WriteFence:
    """Two-phase write-fencing tracker for mutating editor RPCs.

    `dispatched` is set immediately before any mutating RPC or disk write.
    `confirmed` is set only after the mutating RPC returns a valid receipt
    (or command `groupId`), distinguishing an unconfirmed in-flight mutation
    (where blind global undo is unsafe) from a confirmed mutation that can
    be rolled back cleanly.
    """

    dispatched: bool = False
    confirmed: bool = False

    def mark_dispatched(self) -> None:
        self.dispatched = True
        self.confirmed = False

    def mark_confirmed(self) -> None:
        self.dispatched = True
        self.confirmed = True

    def reset(self) -> None:
        self.dispatched = False
        self.confirmed = False


class LcedaCliAdapter:
    """`BoardAdapter` backed by `lceda-pro 4.1.126+` with snapshot-verified rollback."""

    def __init__(
        self,
        client: LcedaCliClient | None = None,
        *,
        project_path: Path | None = None,
        epcb2_path: Path | None = None,
        session_id: str | None = None,
        headless: bool = True,
        auto_repour: bool = True,
        line_readback: Callable[[], BoardGeometry] | None = None,
        layer_id_to_name: Mapping[int, str] | None = None,
    ) -> None:
        self._client = client or LcedaCliClient()
        self._project_path = project_path
        self._epcb2_path = epcb2_path
        self._session_id = session_id
        self._headless = headless
        self._auto_repour = auto_repour
        self._owns_session = False
        self._snapshots: dict[str, FileSnapshot] = {}
        self._line_undo: dict[str, tuple[str, str, dict]] = {}
        self._line_digest: dict[str, str] = {}
        self._line_readback = line_readback
        self._line_uncertain = False
        self._uncertain = False
        # Board-specific layer map used to resolve patch layer names -> JLC layer IDs.
        # Populated explicitly or from the last successful `load_board()`.
        self._layer_id_to_name: dict[int, str] | None = (
            dict(layer_id_to_name) if layer_id_to_name else None
        )

    @property
    def client(self) -> LcedaCliClient:
        return self._client

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def layer_id_to_name(self) -> dict[int, str] | None:
        return dict(self._layer_id_to_name) if self._layer_id_to_name else None

    def _ensure_session(self) -> str:
        if self._session_id is not None:
            return self._session_id
        self._session_id = self._client.open_session(self._project_path, headless=self._headless)
        self._owns_session = True
        return self._session_id

    def close(self, *, destroy: bool = True) -> None:
        if self._session_id is not None and self._owns_session:
            try:
                self._client.close_session(self._session_id, destroy=destroy)
            finally:
                self._session_id = None
                self._owns_session = False

    def _teardown_owned_session(
        self, sid: str | None = None, *, abort: bool = False
    ) -> tuple[bool, str | None]:
        active_sid = sid or self._session_id
        if active_sid is None or not self._owns_session:
            return True, None
        ok = True
        err: str | None = None
        try:
            if abort:
                if self._client.abort_session(active_sid) is False:
                    ok = False
                    err = "Owned session abort returned False."
            else:
                close_exc: Exception | None = None
                try:
                    closed = self._client.close_session(active_sid, destroy=True)
                except LcedaCliError as exc:
                    closed = False
                    close_exc = exc
                if closed is False:
                    try:
                        if self._client.abort_session(active_sid) is False:
                            ok = False
                            err = "Owned session close and abort returned False."
                    except LcedaCliError as abort_exc:
                        ok = False
                        if close_exc is not None:
                            err = (
                                f"Failed to close ({type(close_exc).__name__}: {close_exc}) "
                                f"or abort ({type(abort_exc).__name__}: {abort_exc}) owned session."
                            )
                        else:
                            err = (
                                f"Owned session close returned False and abort failed "
                                f"({type(abort_exc).__name__}: {abort_exc})."
                            )
        except LcedaCliError as abort_exc:
            ok = False
            err = f"Failed to abort owned session ({type(abort_exc).__name__}): {abort_exc}"
        finally:
            self._session_id = None
            self._owns_session = False
        return ok, err

    def __enter__(self) -> LcedaCliAdapter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close(destroy=True)

    def load_board(self, project_path: Path) -> BoardGeometry:
        self._project_path = project_path
        try:
            from eprjphys.adapters.jlc_eprj3 import load_jlc_board

            board = load_jlc_board(project_path)
        except Exception:
            return BoardGeometry(name=project_path.stem, source_eda="jlc-eprj3")
        if board.layer_id_to_name:
            self._layer_id_to_name = dict(board.layer_id_to_name)
        return board

    def _apply_lines(self, patch: AdditivePatch) -> int:
        """Bind the requested file and LINE ledger before the first mutation."""
        from eprjphys.adapters.jlc_eprj3 import load_jlc_board
        from eprjphys.patching.corridor import Scene
        from eprjphys.patching.line_edits import parse_routes

        key = patch.patch_id
        if key in self._line_undo:
            raise LcedaValidationError("LINE patch already applied")
        path = self._epcb2_path
        snap = capture_snapshot(path) if path and path.is_file() else None
        if snap:
            board = load_jlc_board(snap.path)
        elif self._session_id and not self._owns_session and self._line_readback:
            board = self._line_readback()
        else:
            raise LcedaValidationError("A PCB file or live geometry reader is required")
        Scene(board, params=patch.params).validate(parse_routes(patch))
        if board.layer_id_to_name:
            self._layer_id_to_name = dict(board.layer_id_to_name)

        sid = self._ensure_session()
        if self._owns_session:
            self._activate_batch_target(sid, snap)
        code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
        if snap:
            if compute_sha256(path.read_bytes()) != snap.sha256:
                raise LcedaValidationError("PCB changed before LINE edit")
            args["uuid"] = _pcb_uuid(snap)
        # Lost transport or a malformed receipt leaves the editor state
        # unknown. Never follow it with a second write or a global undo.
        self._line_uncertain = True
        reply = self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
        undo = undo_args(args, reply.value)
        self._line_undo[key] = (sid, dumps_canonical(patch), undo)
        self._line_uncertain = False
        if snap:
            self._snapshots[key] = snap
        try:
            repours = self._client.rebuild_copper_pours(sid) if self._auto_repour else 0
            if not self._client.save_document(sid):
                raise LcedaValidationError("LINE save failed")
            if snap:
                if path.suffix.lower() == ".epcb2" and not self._client.validate_format(path).ok:
                    raise LcedaValidationError("Invalid PCB after LINE save")
                require_lines(load_jlc_board(path), patch, edited=True)
                self._line_digest[key] = compute_sha256(path.read_bytes())
            else:
                require_lines(self._line_readback(), patch, edited=True)
            return repours
        except Exception:
            self._rollback_lines(patch)
            raise

    def _rollback_lines(self, patch: AdditivePatch) -> None:
        key = patch.patch_id
        if key not in self._line_undo:
            # Never undo an unrelated editor command, even on repeated recovery.
            return
        if key != next(reversed(self._line_undo)):
            raise LcedaValidationError("Rollback LINE patches in reverse order")
        sid, recorded, args = self._line_undo[key]
        if recorded != dumps_canonical(patch) or sid != self._session_id:
            raise LcedaValidationError("Stale LINE journal")
        snap = self._snapshots.get(key)
        digest = self._line_digest.get(key)
        if digest and snap is not None and compute_sha256(snap.path.read_bytes()) != digest:
            raise LcedaValidationError("PCB changed after LINE save; reconcile first")
        self._line_uncertain = True
        result = self._client.invoke(sid, "patch:reverse_lines", args=args, code=LINE_SCRIPT)
        require_inverse(args, result.value)
        if self._auto_repour:
            self._client.rebuild_copper_pours(sid)
        if not self._client.save_document(sid):
            raise LcedaValidationError("LINE recovery save failed")
        if snap:
            from eprjphys.adapters.jlc_eprj3 import load_jlc_board

            require_lines(load_jlc_board(snap.path), patch, edited=False)
            # The editor can re-serialize unrelated records on save. Restore the
            # initial bytes only on the verified, exclusive file-based path.
            if self._owns_session and not restore_snapshot(snap):
                raise LcedaValidationError("LINE snapshot checksum mismatch")
        else:
            assert self._line_readback is not None
            require_lines(self._line_readback(), patch, edited=False)
        self._line_uncertain = False
        self._snapshots.pop(key, None)
        self._line_digest.pop(key, None)
        self._line_undo.pop(key)

    def _transactional_lines(self, patch: AdditivePatch) -> TransactionalPatchResult:
        """Compare whole DRC multisets, not error counts; prove recovery too."""
        result = TransactionalPatchResult(patch.patch_id, status="cli_error")
        applied = False
        before: DrcReport | None = None
        try:
            if self._session_id is None:
                if not self._epcb2_path:
                    raise LcedaValidationError("A PCB file or an active session is required")
                self._activate_batch_target(
                    self._ensure_session(), capture_snapshot(self._epcb2_path)
                )
            before = self.run_drc()
            if not complete_drc(before):
                raise LcedaValidationError("Incomplete baseline DRC")
            result.baseline_drc_errors = before.error_count
            result.repour_count = self._apply_lines(patch)
            applied = True
            after = self.run_drc()
            result.after_drc_errors = after.error_count
            result.new_drc_issues = diff_drc_reports(before, after)
            if not complete_drc(after) or result.new_drc_issues:
                raise LcedaValidationError("New or incomplete LINE DRC result")
            result.status = "applied"
        except Exception as exc:
            result.message = sanitize_error_text(str(exc))
            result.validation_ok = False
            if self._line_uncertain:
                result.status = "uncertain"
            if applied:
                try:
                    self._rollback_lines(patch)
                    restored = self.run_drc()
                    if before is not None and same_drc(before, restored):
                        result.status = "rolled_back"
                        result.rollback_verified = True
                    else:
                        result.message = "Restored DRC fingerprint mismatch"
                except Exception as undo_error:
                    result.message = sanitize_error_text(str(undo_error))
                if not result.rollback_verified:
                    self._line_uncertain = True
                    result.status = "uncertain"
        return result

    def _uncertain_message(self) -> str | None:
        if self._line_uncertain:
            return "Reconcile the unverified LINE edit first"
        if self._uncertain:
            return "Reconcile the unverified rollback state first"
        return None

    def apply_patch(self, patch: AdditivePatch) -> None:
        if widening_disabled(patch.kind):
            raise LcedaValidationError("Unsupported patch kind")
        if msg := self._uncertain_message():
            raise LcedaValidationError(msg)
        if is_line_plan(patch):
            self._apply_lines(patch)
            return
        snap: FileSnapshot | None = None
        if self._epcb2_path is not None and self._epcb2_path.is_file():
            snap = capture_snapshot(self._epcb2_path)
            self._snapshots[patch.patch_id] = snap

        fence = _WriteFence()
        try:
            sid = self._ensure_session()
            if self._owns_session:
                self._activate_batch_target(sid, snap)
            code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
            fence.mark_dispatched()
            self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
            fence.mark_confirmed()
            if self._auto_repour:
                self._client.rebuild_copper_pours(sid)
            if not self._client.save_document(sid):
                raise LcedaCliError("Document save failed")

            if self._epcb2_path is not None and self._epcb2_path.is_file():
                validation = self._client.validate_format(self._epcb2_path)
                if not validation.ok:
                    first = (
                        validation.problems[0].message if validation.problems else "schema error"
                    )
                    raise LcedaValidationError(
                        f"Post-patch format validate failed ({validation.error_count} errors): "
                        f"{first}"
                    )
        except Exception:
            popped = self._snapshots.pop(patch.patch_id, None) or snap
            disk_ok = False
            if popped is not None:
                try:
                    disk_ok = restore_snapshot(popped)
                except OSError:
                    disk_ok = False
            undo_ok = not fence.dispatched
            if fence.confirmed and self._session_id is not None:
                try:
                    undo_resp = self._client.invoke(
                        self._session_id,
                        LCEDA_API_METHODS["doc_undo_last_command_group"],
                        code="return await eda.pcb_Document.undoLastCommandGroup();",
                    )
                    undo_ok = undo_resp.value is not False
                except LcedaCliError:
                    undo_ok = False
            if (fence.dispatched and (not undo_ok or popped is None or not disk_ok)) or (
                popped is not None and not disk_ok
            ):
                self._uncertain = True
            raise

    def rollback_patch(self, patch: AdditivePatch) -> None:
        if self._uncertain:
            raise LcedaValidationError("Reconcile the unverified rollback state first")
        if self._line_uncertain and patch.patch_id not in self._line_undo:
            raise LcedaValidationError("Reconcile the unverified LINE edit first")
        if is_line_plan(patch) or patch.patch_id in self._line_undo:
            self._rollback_lines(patch)
            return
        snap = self._snapshots.pop(patch.patch_id, None)
        disk_error: Exception | None = None
        if snap is not None:
            try:
                verified = restore_snapshot(snap)
            except OSError as exc:
                disk_error = exc
            else:
                if not verified:
                    disk_error = LcedaCliCrashError(
                        f"SHA-256 verification failed while restoring snapshot for {snap.path}"
                    )
        undo_error: Exception | None = None
        if self._session_id is not None:
            try:
                undo_resp = self._client.invoke(
                    self._session_id,
                    LCEDA_API_METHODS["doc_undo_last_command_group"],
                    code="return await eda.pcb_Document.undoLastCommandGroup();",
                )
            except LcedaCliError as exc:
                undo_error = exc
            else:
                if undo_resp.value is False:
                    undo_error = LcedaCliError(
                        "Editor undoLastCommandGroup returned False during rollback"
                    )
        if disk_error is not None or undo_error is not None:
            self._uncertain = True
            raise disk_error or undo_error

    def run_drc(self) -> DrcReport:
        sid = self._ensure_session()
        return self._client.run_detailed_drc(sid)

    def _activate_batch_target(self, sid: str, snapshot: FileSnapshot | None) -> None:
        """An opened project need not have an active document in headless mode."""
        uuid = _pcb_uuid(snapshot) if snapshot is not None else None
        # CLI session creation can finish before the editor indexes its PCBs.
        # Only retry read-only activation, never a write or command-group commit.
        for delay in (0, 0.5, 1.5, 3):
            if delay:
                sleep(delay)
            response = self.client.invoke(
                sid, "stitch:activate", args={"uuid": uuid}, code=_ACTIVATE_PCB_SCRIPT
            )
            if response.value is True:
                return
        raise LcedaValidationError("The selected PCB document is not active")

    def apply_batch_patches_with_prune(
        self, patches: Any, *, max_prune_rounds: int = 3, allow_pour_splits: bool = False
    ) -> dict[str, Any]:
        """Keep each trial group open through detailed DRC. Save only the clean subset."""
        if msg := self._uncertain_message():
            raise LcedaValidationError(msg)
        pending = list(patches)
        if not pending:
            return {"status": "no_changes", "applied_ids": [], "pruned_ids": []}
        if not self._epcb2_path or not self._epcb2_path.is_file():
            raise ValueError("Batch write requires a snapshot of the target PCB file")
        if len({p.patch_id for p in pending}) != len(pending) or any(
            p.kind not in (PatchKind.ADD_STITCHING_VIA, PatchKind.ADD_PAD_VIA) for p in pending
        ):
            raise ValueError("Expected unique stitch and fanout patches")
        snapshot = capture_snapshot(self._epcb2_path)
        pruned: list[str] = []
        violations: list[dict[str, Any]] = []
        fence = _WriteFence()
        group = None
        committed = False
        sid = self._ensure_session()

        def finish(action: str) -> None:
            nonlocal group
            method = "eda.pcb_Document." + action + "CommandGroup"
            response = self.client.invoke(
                sid, method, args={"id": group}, code=f"return await {method}(__CLI__.args.id);"
            )
            if response.value is False:
                raise LcedaCliError(f"{action} failed")
            group = None
            if action == "rollback":
                fence.reset()

        def detailed() -> DrcReport:
            report = self.client.run_detailed_drc(sid)
            if any(i.rule == "INCOMPLETE_RESULT" for i in report.issues) or (
                not report.passed and not report.issues
            ):
                raise LcedaCliError("Incomplete DRC")
            return report

        try:
            if self._owns_session:
                self._activate_batch_target(sid, snapshot)
            baseline = detailed()
            for attempt in range(min(3, max(0, max_prune_rounds)) + 1):
                args = [_build_patch_invoke_script(p, self._layer_id_to_name)[1] for p in pending]
                # Keep large payloads in invoke's temporary --code-file, off the command line.
                code = (
                    _CREATE_VIA
                    + "const batch = "
                    + json.dumps(args, allow_nan=False)
                    + _BATCH_VIA_TAIL_SCRIPT
                )
                fence.mark_dispatched()
                response = self.client.invoke(sid, "patch:stitch_batch", code=code)
                group = response.value.get("groupId") if isinstance(response.value, dict) else None
                if group is None or group is False or group == "":
                    group = None
                    raise LcedaCliError("Missing batch command group")
                fence.mark_confirmed()
                # LC EDA can return an object for a line that never becomes a
                # document primitive. Roll back even its successfully created
                # siblings before retrying the other, independent patches.
                missing = response.value.get("missingStubs")
                if missing:
                    finish("rollback")
                    ids = {pending[i].patch_id for i in missing}
                    if len(ids) >= len(pending) or attempt >= min(3, max_prune_rounds):
                        raise LcedaValidationError("Unconfirmed fanout lines")
                    pruned.extend(sorted(ids))
                    violations.extend(
                        {
                            "rule": "STUB_READBACK_FAILED",
                            "x_mm": p.params["x_mm"],
                            "y_mm": p.params["y_mm"],
                        }
                        for p in pending
                        if p.patch_id in ids
                    )
                    pending = [p for p in pending if p.patch_id not in ids]
                    continue
                self.client.rebuild_copper_pours(sid)
                after = detailed()
                errors = [
                    i for i in diff_drc_reports(baseline, after) if i.severity.lower() == "error"
                ]
                if not errors:
                    finish("commit")
                    committed = True
                    if not self.client.save_document(sid):
                        raise LcedaCliError("Document save failed")
                    if (
                        snapshot.path.suffix.lower() == ".epcb2"
                        and not self.client.validate_format(snapshot.path).ok
                    ):
                        raise LcedaValidationError("Post-save format validation failed")
                    if self._owns_session:
                        from eprjphys.adapters.jlc_eprj3 import load_jlc_board

                        reread = load_jlc_board(snapshot.path)
                        for p in pending:
                            xy = (p.params["x_mm"], p.params["y_mm"])
                            if not any(
                                v.net == p.net and math.dist(xy, (v.x_mm, v.y_mm)) < 0.01
                                for v in reread.vias
                            ):
                                raise LcedaValidationError("Saved PCB lacks a requested via")
                            if p.kind == PatchKind.ADD_PAD_VIA and not _saved_stub_is_connected(
                                reread, p
                            ):
                                raise LcedaValidationError("Saved PCB lacks a requested stub")
                    return {
                        "status": "applied",
                        "applied_ids": [p.patch_id for p in pending],
                        "pruned_ids": pruned,
                        "new_errors": 0,
                        "rounds": attempt + 1,
                        "violations": violations,
                    }
                finish("rollback")
                culprit_ids = {_culprit(i, pending) for i in errors}
                violations.extend(
                    {"rule": i.rule, "x_mm": i.x_mm, "y_mm": i.y_mm} for i in errors
                )
                if (None in culprit_ids and not allow_pour_splits) or attempt >= max_prune_rounds:
                    break
                culprit_ids.discard(None)
                if not culprit_ids or len(culprit_ids) == len(pending) or attempt >= 3:
                    break
                pruned.extend(sorted(str(cid) for cid in culprit_ids))
                pending = [p for p in pending if p.patch_id not in culprit_ids]
            raise LcedaValidationError("New DRC violations remain")
        except Exception as exc:
            editor_rollback = not fence.dispatched
            timed_out = isinstance(exc, LcedaCliTimeoutError)
            try:
                if group is not None:
                    finish("rollback")
                    editor_rollback = True
                elif committed:
                    result = self.client.invoke(
                        sid, LCEDA_API_METHODS["doc_undo_last_command_group"]
                    )
                    editor_rollback = result.value is not False
                    if editor_rollback:
                        fence.reset()
            except Exception as rb_exc:
                editor_rollback = False
                if isinstance(rb_exc, LcedaCliTimeoutError):
                    timed_out = True
            if self._owns_session:
                teardown_ok, _ = self._teardown_owned_session(sid, abort=timed_out)
                if not teardown_ok:
                    editor_rollback = False
                    self._uncertain = True
            try:
                verified = (
                    snapshot.path.is_file()
                    and compute_sha256(snapshot.path.read_bytes()) == snapshot.sha256
                )
                if not verified:
                    verified = restore_snapshot(snapshot)
            except OSError:
                verified = False
            rollback_ok = bool(editor_rollback and verified)
            if not rollback_ok:
                self._uncertain = True
            return {
                "status": "rolled_back" if rollback_ok else "uncertain",
                "applied_ids": [],
                "pruned_ids": pruned,
                "message": str(exc),
                "violations": violations,
                "rollback_verified": rollback_ok,
                "editor_rollback": editor_rollback,
            }

    def apply_patch_transactionally(
        self,
        patch: AdditivePatch,
        *,
        dry_run: bool = False,
        patch_writer: Callable[[Path, AdditivePatch], None] | None = None,
    ) -> TransactionalPatchResult:
        """Full snapshot -> apply -> format validate -> repour -> native DRC -> rollback gate."""
        if widening_disabled(patch.kind):
            raise LcedaValidationError("Unsupported patch kind")
        if dry_run:
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="dry_run",
                message=f"Dry-run preview: {patch.kind.value} on {patch.net} ({patch.layer}).",
            )

        if msg := self._uncertain_message():
            return TransactionalPatchResult(
                patch.patch_id,
                "uncertain",
                validation_ok=False,
                rollback_verified=False,
                message=msg,
            )
        if is_line_plan(patch):
            if patch_writer is not None:
                return TransactionalPatchResult(
                    patch.patch_id,
                    "validation_failed",
                    validation_ok=False,
                    message="A custom writer cannot supply native LINE receipts",
                )
            return self._transactional_lines(patch)
        if patch_writer is not None and self._session_id is not None and not self._owns_session:
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="validation_failed",
                validation_ok=False,
                rollback_verified=False,
                message=(
                    "Custom patch_writer requires an adapter-owned session so disk edits "
                    "can be reloaded; externally injected session_id is not supported."
                ),
            )
        snapshot: FileSnapshot | None = None
        sid: str | None = None
        baseline: DrcReport | None = None
        fence = _WriteFence()
        written_sha: str | None = None

        def _restore_disk() -> tuple[bool, str | None]:
            if snapshot is None:
                return False, None
            try:
                verified = restore_snapshot(snapshot)
            except OSError as restore_exc:
                return (
                    False,
                    f"Disk snapshot restore failed ({type(restore_exc).__name__}): {restore_exc}",
                )
            if not verified:
                return False, "Disk snapshot SHA-256 verification mismatch after restore."
            return True, None

        def _close_or_abort_owned_session(*, abort: bool = False) -> tuple[bool, str | None]:
            nonlocal sid
            ok, err = self._teardown_owned_session(sid, abort=abort)
            sid = None
            return ok, err

        def _best_effort_undo_or_abort(abort_session: bool = False) -> tuple[bool, str | None]:
            nonlocal sid
            if patch_writer is not None:
                return _close_or_abort_owned_session(abort=abort_session)
            if sid is None:
                return True, None
            editor_ok = True
            undo_err: str | None = None
            if fence.confirmed:
                try:
                    undo_resp = self._client.invoke(
                        sid,
                        LCEDA_API_METHODS["doc_undo_last_command_group"],
                        code="return await eda.pcb_Document.undoLastCommandGroup();",
                    )
                    if undo_resp.value is False:
                        editor_ok = False
                        undo_err = "Editor undoLastCommandGroup returned False."
                except LcedaCliError as undo_exc:
                    editor_ok = False
                    undo_err = f"Editor undo failed ({type(undo_exc).__name__}): {undo_exc}"
            elif fence.dispatched and not (abort_session and self._owns_session):
                editor_ok = False
                undo_err = "Editor mutation outcome is unverified."
            if abort_session and self._owns_session:
                with contextlib.suppress(LcedaCliError):
                    self._client.abort_session(sid)
                self._session_id = None
                self._owns_session = False
                sid = None
            return editor_ok, undo_err

        def _verified_rollback(*, abort_session: bool = False) -> tuple[bool, list[str]]:
            """Restore disk snapshot, rebuild owned session (or undo external), and verify DRC."""
            nonlocal sid
            notes: list[str] = []
            if self._owns_session or patch_writer is not None:
                restored, restore_err = _restore_disk()
                if restore_err:
                    notes.append(restore_err)
                close_ok = True
                if abort_session:
                    if sid is not None:
                        try:
                            self._client.abort_session(sid)
                        except Exception as abort_exc:
                            close_ok = False
                            notes.append(
                                f"Session abort failed ({type(abort_exc).__name__}): {abort_exc}"
                            )
                        finally:
                            self._session_id = None
                            self._owns_session = False
                            sid = None
                elif sid is not None or self._session_id is not None:
                    try:
                        self.close(destroy=True)
                    except Exception as close_exc:
                        close_ok = False
                        notes.append(
                            f"Session close failed ({type(close_exc).__name__}): {close_exc}"
                        )
                    finally:
                        sid = None
                if not restored or not close_ok or baseline is None:
                    self._uncertain = True
                    return False, notes
                try:
                    sid = self._ensure_session()
                    self._activate_batch_target(sid, snapshot)
                    if self._auto_repour:
                        self._client.rebuild_copper_pours(sid)
                    restored_drc = self._client.run_detailed_drc(sid)
                    if same_drc(baseline, restored_drc):
                        return True, notes
                    notes.append("Post-rollback DRC fingerprint mismatch.")
                except Exception as verify_exc:
                    notes.append(
                        f"Post-rollback verification failed ({type(verify_exc).__name__}): "
                        f"{verify_exc}"
                    )
                self._uncertain = True
                with contextlib.suppress(Exception):
                    self.close(destroy=True)
                sid = None
                return False, notes

            editor_ok, undo_err = _best_effort_undo_or_abort(abort_session=False)
            if undo_err:
                notes.append(undo_err)
            restored, restore_err = _restore_disk()
            if restore_err:
                notes.append(restore_err)
            if not editor_ok or not restored or baseline is None or sid is None:
                self._uncertain = True
                return False, notes
            try:
                if self._auto_repour:
                    self._client.rebuild_copper_pours(sid)
                restored_drc = self._client.run_detailed_drc(sid)
                if same_drc(baseline, restored_drc):
                    return True, notes
                notes.append("Post-rollback DRC fingerprint mismatch.")
            except Exception as verify_exc:
                notes.append(
                    f"Post-rollback DRC verification failed ({type(verify_exc).__name__}): "
                    f"{verify_exc}"
                )
            self._uncertain = True
            return False, notes

        def _with_restore_note(base_msg: str, *notes: str | None) -> str:
            joined = "; ".join(n for n in notes if n)
            return f"{base_msg} [{joined}]" if joined else base_msg

        try:
            if self._epcb2_path is not None and self._epcb2_path.is_file():
                snapshot = capture_snapshot(self._epcb2_path)

            sid = self._ensure_session()
            if self._owns_session:
                self._activate_batch_target(sid, snapshot)
            baseline = self._client.run_detailed_drc(sid)
            if not complete_drc(baseline):
                return TransactionalPatchResult(
                    patch_id=patch.patch_id,
                    status="cli_error",
                    validation_ok=False,
                    baseline_drc_errors=baseline.error_count,
                    after_drc_errors=baseline.error_count,
                    rollback_verified=False,
                    message="Incomplete baseline DRC.",
                )

            if patch_writer is not None:
                if self._epcb2_path is None:
                    raise ValueError("epcb2_path is required when patch_writer is supplied.")
                # Close the pre-patch owned session before mutating disk so no stale
                # in-memory document can survive into post-patch repour/DRC or overwrite disk.
                try:
                    self.close(destroy=True)
                finally:
                    sid = None
                fence.mark_dispatched()
                patch_writer(self._epcb2_path, patch)
                written_sha = (
                    compute_sha256(self._epcb2_path.read_bytes())
                    if self._epcb2_path.is_file()
                    else None
                )
            else:
                code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
                fence.mark_dispatched()
                self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
                fence.mark_confirmed()
                if not self._client.save_document(sid):
                    raise LcedaCliError("Document save failed")

            if self._epcb2_path is not None and self._epcb2_path.is_file():
                val = self._client.validate_format(self._epcb2_path)
                if not val.ok:
                    rollback_verified, notes = _verified_rollback()
                    first = val.problems[0].message if val.problems else "format validation error"
                    return TransactionalPatchResult(
                        patch_id=patch.patch_id,
                        status="validation_failed" if rollback_verified else "uncertain",
                        validation_ok=False,
                        baseline_drc_errors=baseline.error_count,
                        after_drc_errors=baseline.error_count,
                        rollback_verified=rollback_verified,
                        message=_with_restore_note(
                            f"Format validation failed ({val.error_count} errors): {first}",
                            *notes,
                        ),
                    )

            if patch_writer is not None:
                sid = self._ensure_session()
                reloaded_snapshot = (
                    capture_snapshot(self._epcb2_path)
                    if self._epcb2_path is not None and self._epcb2_path.is_file()
                    else snapshot
                )
                self._activate_batch_target(sid, reloaded_snapshot)

            repour_count = 0
            if self._auto_repour:
                repour_count = self._client.rebuild_copper_pours(sid)

            after = self._client.run_detailed_drc(sid)
            new_issues = diff_drc_reports(baseline, after)
            new_errors = [item for item in new_issues if item.severity.lower() == "error"]

            if not complete_drc(after) or new_errors or (baseline.passed and not after.passed):
                rollback_verified, notes = _verified_rollback()
                base_msg = (
                    patch.fallback_advice
                    if complete_drc(after)
                    else f"Incomplete post-patch DRC. {patch.fallback_advice}".strip()
                )
                return TransactionalPatchResult(
                    patch_id=patch.patch_id,
                    status="rolled_back" if rollback_verified else "uncertain",
                    validation_ok=True,
                    repour_count=repour_count,
                    baseline_drc_errors=baseline.error_count,
                    after_drc_errors=after.error_count,
                    new_drc_issues=new_errors or new_issues,
                    rollback_verified=rollback_verified,
                    message=_with_restore_note(base_msg, *notes),
                )

            if patch_writer is not None:
                if repour_count > 0:
                    if not self._client.save_document(sid):
                        raise LcedaCliError("Document save failed")
                    if self._epcb2_path is not None and self._epcb2_path.is_file():
                        post_val = self._client.validate_format(self._epcb2_path)
                        if not post_val.ok:
                            rollback_verified, notes = _verified_rollback()
                            first = (
                                post_val.problems[0].message
                                if post_val.problems
                                else "post-save format validation error"
                            )
                            return TransactionalPatchResult(
                                patch_id=patch.patch_id,
                                status="validation_failed" if rollback_verified else "uncertain",
                                validation_ok=False,
                                repour_count=repour_count,
                                baseline_drc_errors=baseline.error_count,
                                after_drc_errors=after.error_count,
                                rollback_verified=rollback_verified,
                                message=_with_restore_note(
                                    f"Post-save format validation failed ({post_val.error_count} errors): {first}",
                                    *notes,
                                ),
                            )
                    final_sha = (
                        compute_sha256(self._epcb2_path.read_bytes())
                        if self._epcb2_path is not None and self._epcb2_path.is_file()
                        else None
                    )
                    if written_sha is not None and (
                        final_sha is None
                        or (
                            snapshot is not None
                            and written_sha != snapshot.sha256
                            and final_sha == snapshot.sha256
                        )
                    ):
                        rollback_verified, notes = _verified_rollback()
                        return TransactionalPatchResult(
                            patch_id=patch.patch_id,
                            status="rolled_back" if rollback_verified else "uncertain",
                            validation_ok=False,
                            repour_count=repour_count,
                            baseline_drc_errors=baseline.error_count,
                            after_drc_errors=after.error_count,
                            rollback_verified=rollback_verified,
                            message=_with_restore_note(
                                "Post-save disk SHA-256 reverted to pre-patch snapshot; "
                                "editor save may have overwritten patch_writer changes.",
                                *notes,
                            ),
                        )
                else:
                    final_sha = (
                        compute_sha256(self._epcb2_path.read_bytes())
                        if self._epcb2_path is not None and self._epcb2_path.is_file()
                        else None
                    )
                    if written_sha is not None and final_sha != written_sha:
                        rollback_verified, notes = _verified_rollback()
                        return TransactionalPatchResult(
                            patch_id=patch.patch_id,
                            status="rolled_back" if rollback_verified else "uncertain",
                            validation_ok=False,
                            repour_count=repour_count,
                            baseline_drc_errors=baseline.error_count,
                            after_drc_errors=after.error_count,
                            rollback_verified=rollback_verified,
                            message=_with_restore_note(
                                "On-disk SHA-256 drifted from patch_writer output without save.",
                                *notes,
                            ),
                        )
            else:
                if not self._client.save_document(sid):
                    raise LcedaCliError("Document save failed")
                if self._epcb2_path is not None and self._epcb2_path.is_file():
                    final_val = self._client.validate_format(self._epcb2_path)
                    if not final_val.ok:
                        rollback_verified, notes = _verified_rollback()
                        first = (
                            final_val.problems[0].message
                            if final_val.problems
                            else "format validation error"
                        )
                        return TransactionalPatchResult(
                            patch_id=patch.patch_id,
                            status="validation_failed" if rollback_verified else "uncertain",
                            validation_ok=False,
                            repour_count=repour_count,
                            baseline_drc_errors=baseline.error_count,
                            after_drc_errors=after.error_count,
                            rollback_verified=rollback_verified,
                            message=_with_restore_note(
                                f"Post-save format validation failed "
                                f"({final_val.error_count} errors): {first}",
                                *notes,
                            ),
                        )
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="applied",
                validation_ok=True,
                repour_count=repour_count,
                baseline_drc_errors=baseline.error_count,
                after_drc_errors=after.error_count,
                new_drc_issues=[],
                rollback_verified=False,
                message=f"Applied {patch.kind.value} cleanly with 0 new DRC errors.",
            )

        except Exception as exc:
            is_timeout = isinstance(exc, LcedaCliTimeoutError)
            if fence.dispatched:
                rollback_verified, notes = _verified_rollback(abort_session=is_timeout)
                status = "cli_error" if rollback_verified else "uncertain"
            else:
                notes = []
                rollback_verified = False
                status = "cli_error"
                if is_timeout and self._owns_session and sid is not None:
                    with contextlib.suppress(LcedaCliError):
                        self._client.abort_session(sid)
                    self._session_id = None
                    self._owns_session = False
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status=status,
                validation_ok=False,
                rollback_verified=rollback_verified,
                message=_with_restore_note(
                    f"{type(exc).__name__}: {sanitize_error_text(str(exc))}",
                    *(sanitize_error_text(n) for n in notes if n),
                ),
            )


__all__ = [
    "CommandRunner",
    "DrcIssue",
    "DrcReport",
    "FileSnapshot",
    "FormatProblem",
    "FormatValidationResult",
    "ISOLATED_CWD_DIRNAME",
    "ImportChangesDiagnosis",
    "LCEDA_API_METHODS",
    "LCEDA_CLI_ENV_VARS",
    "LCEDA_TESTED_VERSION",
    "LcedaCliAdapter",
    "LcedaCliClient",
    "LcedaCliCrashError",
    "LcedaCliError",
    "LcedaCliTimeoutError",
    "LcedaResponse",
    "LcedaValidationError",
    "POUR_EMPTY_FILL_CODE",
    "PourRebuildResult",
    "ProcessSpawner",
    "SessionInfo",
    "TransactionalPatchResult",
    "_CREATE_VIA",
    "_build_patch_invoke_script",
    "_culprit",
    "_format_problem_sort_key",
    "_is_cold_bridge_error",
    "_is_doctor_connected",
    "_layer_id_from_name",
    "_mm_to_mil",
    "_normalize_layer_label",
    "_parse_drc_result_payload",
    "_parse_json_envelope",
    "_pcb_uuid",
    "_saved_stub_is_connected",
    "_standard_lceda_install_candidates",
    "_track_lceda_telemetry",
    "capture_snapshot",
    "compute_sha256",
    "diagnose_import_changes_result",
    "diff_drc_reports",
    "drc_issue_identity",
    "get_isolated_lceda_cwd",
    "resolve_lceda_cli_executable",
    "restore_snapshot",
]
