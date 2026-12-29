"""One saved PCB change, one locked hardware revision and its CI evidence."""

from __future__ import annotations

import contextlib
import json
import uuid
from pathlib import Path
from threading import RLock

from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.ci_runner import _resolve_intent_path, run_ci_pipeline
from eprjphys.vcs.lifecycle import (
    apply_yaml,
    editor_source_changed,
    event,
    fence_path,
    load_policy,
    managed_reexport,
    read_fence,
    workspace_lock,
)
from eprjphys.vcs.manifest import default_manifest, load_manifest, validate_manifest
from eprjphys.vcs.report_queries import read_gate
from eprjphys.vcs.store import (
    HardwareRepo,
    LockConflictError,
    _atomic_write_json,
    _parse_utc,
    _utc_now,
    snapshot_yaml,
)

# Serialize acquisition in a shared engine. The repository lease covers the run.
_acquire = RLock()


def _settings(root, board, args):
    import yaml

    path = next((root / n for n in ("eprjphys.yaml", "eprjphys.yml") if (root / n).is_file()), None)
    manifest = load_manifest(path) if path else default_manifest(board_path=board.name)
    errors = validate_manifest(manifest)
    target = args.get("target", "pr-fast")
    if errors or target not in manifest.targets:
        raise ValueError(f"Invalid CI manifest or target {target}: {errors}")
    data = {k: args[k] for k in ("intent", "rule_overrides", "layout_limits") if k in args}
    if "intent" not in data:
        source = _resolve_intent_path(manifest, manifest_path=path, board_path=board)
        if manifest.project.intent and source is None:
            raise ValueError("Cannot snapshot the configured power intent")
        source = source or root / "power-intent.yaml"
        if source.is_file():
            data["intent"] = yaml.safe_load(read_board_bytes(source))
    from eprjphys.solvers.design_review import validate_review

    review = args.get("review", {})
    validate_review(review)
    from eprjphys.core.ota_registry import get_active_ota_snapshot

    settings = dict(
        schema=3,
        policy=load_policy(root).model_dump(),
        yaml_files=snapshot_yaml(HardwareRepo(root)),
        target=target,
        manifest=manifest.to_dict(),
        review=review,
        rules_revision=get_active_ota_snapshot().sha256,
        **data,
    )
    return path, manifest, settings


def _checkpoint(args, repo, board, owner, lease, txid):
    root = repo.root_dir
    result = {}
    try:
        snapshot = {}
        status = repo.status(board, snapshot_out=snapshot)
        head = status["head_commit_id"]
        if args["expected_head"] != (head or "unborn") or status["branch"] != args["_branch"]:
            return dict(
                ok=False,
                error_code="STALE_HEAD",
                head_commit_id=head,
                error="Re-read hardware history before another edit.",
            )
        path, manifest, settings = _settings(root, board, args)
        encoded = json.dumps(settings, sort_keys=True, allow_nan=False, ensure_ascii=False).encode()
        digest = repo.put_blob(encoded)
        last = repo.get_commit(head) if head else {}
        same = (
            last.get("settings_blob") == digest
            and not status["raw_changed"]
            and (
                not repo._encryption_key()
                or last.get("editor_source_blob")
                == repo.editor_blob(status["source_sha256"], working=True)
            )
            and last.get("board_relpath") == status["board_relpath"]
        )
        record = (
            last
            if same
            else repo.commit(
                board,
                args["message"],
                author=args.get("author", "agent"),
                owner=owner,
                lock_token=lease["lock_id"],
                require_lock=True,
                settings_blob=digest,
                expected_source=status["source_sha256"],
                precomputed_snapshot=snapshot or None,
            )
        )
        cid = record["commit_id"]
        parent = next(iter(record["parent_ids"]), None)
        target = settings["target"]
        result.update(
            commit_id=cid, parent_id=parent, created=not same, target=target, settings_blob=digest
        )
        event(repo, txid, state="verifying", commit_id=cid, parent_id=parent)
        selector = dict(repo_root=str(root), commit_id=cid, target=target)
        previous = next(
            (
                r
                for r in reversed(repo.read_ledger(commit_id=cid, limit=0))
                if r.get("target") == target
                and r.get("settings_blob") == digest
                and r.get("report_id")
            ),
            None,
        )
        if (
            same
            and previous
            and not args.get("refresh")
            and "host_drc" not in args
            and not previous.get("host_drc_supplied")
            and previous.get("exit_code") in (0, 1)
        ):
            report = read_gate("scorecard", {**selector, "report_id": previous["report_id"]})
            result["reused"] = True
        else:
            report = run_ci_pipeline(
                board,
                manifest=manifest,
                manifest_path=path,
                target=target,
                repo_root=root,
                commit_id=cid,
                base_ref=parent,
                host_drc=args.get("host_drc"),
                intent_override=settings.get("intent"),
                rule_overrides=settings.get("rule_overrides"),
                layout_limit_overrides=settings.get("layout_limits"),
                review=settings["review"],
                settings_blob=digest,
            )
            result["reused"] = False
        result.update(
            {
                k: report.get(k)
                for k in (
                    "report_id",
                    "status",
                    "exit_code",
                    "signoff",
                    "release_review",
                    "recording_error",
                    "conditions_hash",
                )
            }
        )
        result["ok"] = (
            bool(result["report_id"])
            and not result["recording_error"]
            and result["exit_code"] in (0, 1)
            and bool(report.get("source_integrity_verified"))
        )
        result["passed"] = (
            result["ok"]
            and result["exit_code"] == 0
            and (result["signoff"] or {}).get("level") != "fail"
        )
        result["host_drc_supplied"] = "host_drc" in args
        result["review"] = report.get("design_review", {})
        if not result["ok"]:
            result["error"] = (
                "Revision exists but CI evidence is incomplete. Inspect timeline and journal."
            )
            result["findings"] = report.get("findings", [])[:3]
        elif parent:
            try:
                diff = read_gate(
                    "regression",
                    {**selector, "report_id": result["report_id"], "base_ref": parent, "limit": 3},
                )
                result["comparison"] = diff
            except ValueError as exc:
                result["comparison"] = {"available": False, "reason": str(exc)}
        if result.get("release_review"):
            evidence = dict(result["release_review"])
            if not result["ok"]:
                evidence["ready"] = False
                evidence["gaps"] = [*evidence["gaps"], "evidence_not_archived"]
            if parent:
                evidence["comparison_supported"] = bool(
                    (result.get("comparison") or {}).get("comparable")
                )
            result["release_review"] = evidence
        return result
    except Exception as exc:
        if "commit_id" not in result:
            raise
        return {**result, "ok": False, "error_code": "CI_INCOMPLETE", "error": str(exc)}


def _revision_settings(repo, board, record, target):
    if record.get("settings_blob"):
        return json.loads(repo.get_blob(record["settings_blob"]))
    return _settings(repo.root_dir, board, {"target": target})[2]


def _verify(repo, board, record, settings):
    """Never carry failed-revision host DRC or a previous pass into a new verification."""
    from eprjphys.vcs.manifest import parse_manifest_dict

    path = next(
        (
            repo.root_dir / n
            for n in ("eprjphys.yaml", "eprjphys.yml")
            if (repo.root_dir / n).is_file()
        ),
        None,
    )
    report = run_ci_pipeline(
        board,
        manifest=parse_manifest_dict(settings["manifest"]),
        manifest_path=path,
        target=settings["target"],
        repo_root=repo.root_dir,
        commit_id=record["commit_id"],
        base_ref=next(iter(record["parent_ids"]), None),
        host_drc=None,
        intent_override=settings.get("intent"),
        rule_overrides=settings.get("rule_overrides"),
        layout_limit_overrides=settings.get("layout_limits"),
        review=settings.get("review", {}),
        settings_blob=record.get("settings_blob"),
    )
    passed = bool(
        report.get("report_id")
        and report.get("source_integrity_verified")
        and not report.get("recording_error")
        and report.get("exit_code") == 0
        and (report.get("signoff") or {}).get("level") != "fail"
    )
    return {
        "passed": passed,
        "target": settings["target"],
        **{
            key: report.get(key)
            for key in (
                "report_id",
                "status",
                "exit_code",
                "recording_error",
                "source_integrity_verified",
                "signoff",
            )
        },
    }


def _restore(repo, board, args, owner, lease, head, target, policy, txid):
    current = repo.get_commit(head)
    previous = repo.get_commit(target)
    if current["commit_id"] == previous["commit_id"]:
        raise ValueError("Target revision already is HEAD")
    if (
        current["board_relpath"] != previous["board_relpath"]
        or previous["summary"]["raw_kind"] != "file"
    ):
        raise ValueError("Only a revision of the same PCB file may be restored")
    settings = (
        json.loads(repo.get_blob(previous["settings_blob"]))
        if previous.get("settings_blob")
        else {"target": args.get("target", "pr-fast")}
    )
    expected_yaml = current.get("yaml_files")
    desired_yaml = (
        previous.get("yaml_files", settings.get("yaml_files"))
        if policy.yaml_lifecycle == "restore"
        else None
    )
    managed = bool(repo._encryption_key())
    from_blob = repo.editor_blob(current["source_sha256"], working=True) if managed else None
    to_blob = previous.get("editor_source_blob")
    if managed and not to_blob:
        to_blob = repo.editor_blob(previous["source_sha256"])
    if policy.editor_sync == "required" and (not managed or not args.get("editor_restore")):
        raise ValueError("EDITOR_REQUIRED: synchronize a bound EDA panel before restoring")
    if policy.editor_sync == "required":
        from eprjphys.vcs.lifecycle import editor_source

        editor_source(repo, current["source_sha256"], blob=from_blob)
        editor_source(repo, previous["source_sha256"], blob=to_blob)
    with workspace_lock:
        status = repo.status(board)
        if (
            status["head_commit_id"] != head
            or status["raw_changed"]
            or status["board_relpath"] != current["board_relpath"]
            or status["branch"] != args["_branch"]
        ):
            raise ValueError(
                "STALE_BOARD: HEAD, branch or working file changed. Commit edits first."
            )
        original_yaml = snapshot_yaml(repo)
        if expected_yaml is not None and expected_yaml != original_yaml:
            raise ValueError(
                "STALE_YAML: 项目配置（power-intent.yaml / eprjphys.yaml）有未提交改动，"
                "请先提交改动或使用「覆盖当前工作区」。"
            )
        desired_yaml = desired_yaml or original_yaml
        event(
            repo,
            txid,
            state="restoring",
            from_id=head,
            target_id=previous["commit_id"],
            before_yaml=original_yaml,
        )
        if managed:
            _atomic_write_json(
                fence_path(repo),
                {
                    "board": board.name,
                    "from_sha": current["source_sha256"],
                    "to_sha": previous["source_sha256"],
                    "from_editor_blob": from_blob,
                    "to_editor_blob": to_blob,
                    "transaction_id": txid,
                },
            )
        try:
            repo.checkout(previous["commit_id"], board)
            if desired_yaml != original_yaml:
                apply_yaml(repo, desired_yaml)
            if policy.yaml_lifecycle == "preserve" or not previous.get("settings_blob"):
                settings = _settings(repo.root_dir, board, {"target": settings["target"]})[2]
            settings.update(schema=3, yaml_files=desired_yaml, policy=policy.model_dump())
            encoded = json.dumps(
                settings, sort_keys=True, allow_nan=False, ensure_ascii=False
            ).encode()
            if repo._try_resolve_head() != head or repo.current_branch() != args["_branch"]:
                raise ValueError("STALE_HEAD: branch changed during restore")
            reverse = repo.commit(
                board,
                f"Revert {head} to {previous['commit_id']}: {args.get('message') or 'restore'}",
                author=args.get("author", "agent"),
                owner=owner,
                lock_token=lease["lock_id"],
                require_lock=True,
                expected_source=previous["source_sha256"],
                editor_source_blob=to_blob,
                settings_blob=repo.put_blob(encoded),
                metadata={"reverts": head, "restored_from": previous["commit_id"]},
            )
        except Exception:
            if repo._try_resolve_head() == head:
                try:
                    actual = repo.status(board)["source_sha256"]
                except Exception:
                    actual = None
                if actual in (current["source_sha256"], previous["source_sha256"]):
                    repo.checkout(head, board)
                    if desired_yaml != original_yaml:
                        apply_yaml(repo, original_yaml)
            if managed:
                current_fence = read_fence(repo)
                if current_fence and current_fence.get("transaction_id") == txid:
                    fence_path(repo).unlink(missing_ok=True)
            raise
    cid = reverse["commit_id"]
    event(repo, txid, state="restored", reverse_id=cid)
    out = dict(
        commit_id=cid,
        restored_from=previous["commit_id"],
        reverts=head,
        editor_sync="pending" if managed else "offline",
    )
    if managed and args.get("editor_restore"):
        try:
            args["editor_restore"](repo, board, read_fence(repo))
        except Exception as exc:
            out["editor_error"] = str(exc)
        if not read_fence(repo) and not out.get("editor_error"):
            out["editor_sync"] = "verified"
    should_revalidate = policy.revalidate and (args.get("revalidate", True) is not False)
    if should_revalidate:
        try:
            out["revalidation"] = _verify(repo, board, reverse, settings)
        except Exception as exc:
            out["revalidation"] = {"passed": False, "error": str(exc)}
    else:
        out["revalidation"] = {
            "passed": None,
            "skipped_by_policy": not policy.revalidate,
            **({"skipped_by_request": True} if policy.revalidate else {}),
        }
    out["ok"] = out["editor_sync"] != "pending" and out["revalidation"]["passed"] is not False
    if not out["ok"]:
        out["error_code"] = (
            "EDITOR_SYNC_PENDING" if out["editor_sync"] == "pending" else "REVALIDATION_FAILED"
        )
        out["error"] = out.get("editor_error") or (
            "Reopen the restored PCB and run workbench sync."
            if out["editor_sync"] == "pending"
            else "Reverse revision recorded. Inspect its new CI report."
        )
    return out


def savepoint(args):
    """One lease and one append-only history for commit, revert, retry and verification."""
    root = Path(args["repo_root"]).resolve(strict=True)
    board = Path(args["board_path"]).resolve(strict=True)
    if (
        not board.is_relative_to(root)
        or not board.is_file()
        or (root / ".eprjphys") in board.parents
    ):
        raise ValueError("Use the synchronized PCB inside its hardware repository")
    repo = HardwareRepo(root)
    policy = load_policy(root)
    action = args.get("action", "commit")
    if action not in ("commit", "revert", "verify", "sync"):
        raise ValueError("Unknown transaction action")
    txid = uuid.uuid4().hex
    owner = "transaction-" + txid
    caller_owner = str(args.get("owner") or args.get("author") or "").strip()
    prior_lock = None
    with _acquire:
        try:
            lease = repo.acquire_lock(board, owner, reason="Hardware transaction")
        except LockConflictError as exc:
            norm_board = repo._normalize_target(board)
            active_on_board = [
                lk
                for lk in repo.list_locks(include_expired=False)
                if lk.get("target") == norm_board
            ]
            other_owners = [
                lk for lk in active_on_board if str(lk.get("owner") or "").strip() != caller_owner
            ]
            if (
                exc.lock
                and caller_owner
                and str(exc.lock.get("owner") or "").strip() == caller_owner
                and not other_owners
            ):
                prior_lock = dict(exc.lock)
                lease = repo.acquire_lock(board, owner, reason="Hardware transaction", force=True)
            else:
                raise
    result = {}
    try:
        status = repo.status(board)
        head = status["head_commit_id"]
        args = {**args, "_branch": status["branch"]}
        if args["expected_head"] != (head or "unborn"):
            return dict(
                ok=False,
                error_code="STALE_HEAD",
                head_commit_id=head,
                error="Re-read hardware history before another edit.",
            )
        fence = read_fence(repo)
        if fence and action != "sync":
            return dict(
                ok=False,
                error_code="EDITOR_SYNC_PENDING",
                error="Verify the restored board with workbench transaction --action sync.",
            )
        backup_id = None
        if action == "revert" and head:
            if status["source_sha256"] != args.get("expected_source", status["source_sha256"]) or (
                "expected_branch" in args and status["branch"] != args["expected_branch"]
            ):
                raise ValueError("工作区或分支已变化，请刷新后重试。")
            before = repo.get_commit(head)
            destination = repo.get_commit(args["ref"])
            if (
                destination["board_relpath"] != status["board_relpath"]
                or destination["summary"]["raw_kind"] != "file"
            ):
                raise ValueError("Only a revision of the same PCB file may be restored")
            # Resolve HEAD or branch names before a protective commit advances them.
            args["ref"] = destination["commit_id"]
            source_changed = editor_source_changed(repo, before, status["source_sha256"])
            backup_requested = args.get("snapshot_before_restore") and args.get("expected_source")
            reexport = (
                not backup_requested
                and status["raw_changed"]
                and managed_reexport(
                    repo, board, before, status, document_uuid=args.get("document_uuid")
                )
            )
            if status["raw_changed"] and not (backup_requested or reexport):
                raise ValueError("请先提交改动，或使用覆盖当前工作区。")
            if backup_requested or reexport or source_changed:
                with workspace_lock:
                    if repo._try_resolve_head() != head or repo.current_branch() != args["_branch"]:
                        raise ValueError("分支或最新版本已变化，请刷新后重试。")
                    head_yaml = repo.get_commit(head).get("yaml_files") if head else None
                    yaml_dirty = head_yaml is not None and head_yaml != snapshot_yaml(repo)
                    if status["raw_changed"] or yaml_dirty or source_changed:
                        backup = repo.commit(
                            board,
                            "覆盖前自动快照",
                            author=args.get("author", "agent"),
                            owner=owner,
                            lock_token=lease["lock_id"],
                            require_lock=True,
                            expected_source=status["source_sha256"],
                            metadata={"before_restore": args["ref"]},
                        )
                        head = backup_id = backup["commit_id"]
                        status = repo.status(board)
        if action != "commit" and (
            not head
            or status["raw_changed"]
            or repo.get_commit(head)["board_relpath"] != status["board_relpath"]
        ):
            raise ValueError("A clean working PCB and an existing HEAD are required")
        event(
            repo,
            txid,
            state="started",
            action=action,
            expected_head=head,
            branch=status["branch"],
            policy=policy.model_dump(),
        )
        if action == "sync":
            if fence:
                if fence["board"] != board.name or not args.get("editor_restore"):
                    raise ValueError("EDITOR_REQUIRED: reconnect the original document")
                args["editor_restore"](repo, board, fence)
            if read_fence(repo):
                raise ValueError("EDITOR_SYNC_PENDING: target PCB has not been verified")
            result = {
                "ok": True,
                "editor_sync": "verified" if fence else "no_pending_restore",
                "commit_id": head,
            }
        elif action == "verify":
            record = repo.get_commit(head)
            settings = _revision_settings(repo, board, record, args.get("target", "pr-fast"))
            result = _verify(repo, board, record, settings)
            result.update(ok=result["passed"], commit_id=head)
            if not result["passed"]:
                result.update(
                    error_code="VERIFICATION_FAILED",
                    error="HEAD verification failed. Inspect the new CI report.",
                )
        elif action == "revert":
            result = _restore(repo, board, args, owner, lease, head, args["ref"], policy, txid)
            if backup_id:
                result["backup_id"] = backup_id
        else:
            result = _checkpoint(args, repo, board, owner, lease, txid)
            if result.get("created") and not result.get("passed"):
                signoff = result.get("signoff") or {}
                # A PCB-only quick check may pass CI while full signoff still
                # lacks a schematic netcheck. Keep the failed signoff evidence
                # and release gate, without writing a compensating PCB revision.
                if (
                    result.get("ok")
                    and result.get("target") == "pr-fast"
                    and result.get("exit_code") == 0
                    and result.get("status") == "pass"
                    and signoff.get("level") == "fail"
                    and signoff.get("required_skipped")
                    and not signoff.get("blocking_count")
                ):
                    result["rollback"] = {"skipped": "signoff_incomplete"}
                elif policy.on_ci_failure == "keep" or not head:
                    result["rollback"] = {"skipped": "policy_keep" if head else "no_baseline"}
                else:
                    result["failed_commit_id"] = result["commit_id"]
                    result["ok"] = False
                    result["error_code"] = "CI_FAILED"
                    result.setdefault("error", "CI failed. Check rollback and revalidation.")
                    result["rollback"] = _restore(
                        repo, board, args, owner, lease, result["commit_id"], head, policy, txid
                    )
        result["transaction_id"] = txid
        result["head_commit_id"] = repo._try_resolve_head()
        state = "complete" if result.get("ok") and result.get("passed") is not False else "failed"
        if result.get("rollback", {}).get("skipped") == "signoff_incomplete":
            state = "complete"
        if result.get("rollback", {}).get("ok"):
            state = "rolled_back"
        elif result.get("rollback", {}).get("error_code"):
            result["error_code"] = result["rollback"]["error_code"]
        if read_fence(repo):
            state = "editor_pending"
        event(
            repo,
            txid,
            state=state,
            head_commit_id=result["head_commit_id"],
            report_id=result.get("report_id"),
            revalidation=result.get("rollback", result).get("revalidation"),
        )
        result["transaction_state"] = state
        return result
    except Exception as exc:
        event(repo, txid, state="blocked", error_type=type(exc).__name__)
        return {
            **result,
            "ok": False,
            "transaction_id": txid,
            "head_commit_id": repo._try_resolve_head(),
            "error_code": "TRANSACTION_BLOCKED",
            "error": str(exc),
        }
    finally:
        with _acquire:
            repo.release_lock(board, owner, lock_id=lease["lock_id"])
            if prior_lock is not None:
                remaining_ttl = int(prior_lock.get("ttl_seconds") or 3600)
                if prior_lock.get("expires_at_utc"):
                    try:
                        expires = _parse_utc(str(prior_lock["expires_at_utc"]))
                        rem = int((expires - _utc_now()).total_seconds())
                        remaining_ttl = max(60, rem)
                    except ValueError:
                        pass
                new_base = repo._head_source_sha256_for_target(repo._normalize_target(board))
                with contextlib.suppress(Exception):
                    repo.acquire_lock(
                        board,
                        str(prior_lock["owner"]),
                        scope=str(prior_lock.get("scope") or "board"),
                        base_sha256=(
                            new_base if new_base is not None else prior_lock.get("base_sha256")
                        ),
                        reason=str(prior_lock.get("reason") or ""),
                        ttl_seconds=remaining_ttl,
                    )
