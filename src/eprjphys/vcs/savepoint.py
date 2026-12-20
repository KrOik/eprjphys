"""One saved PCB change, one locked hardware revision and its CI evidence."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from threading import RLock

from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.ci_runner import _resolve_intent_path, run_ci_pipeline
from eprjphys.vcs.manifest import default_manifest, load_manifest, validate_manifest
from eprjphys.vcs.report_queries import read_gate
from eprjphys.vcs.store import HardwareRepo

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
        schema=2,
        target=target,
        manifest=manifest.to_dict(),
        review=review,
        rules_revision=get_active_ota_snapshot().sha256,
        **data,
    )
    return path, manifest, settings


def savepoint(args):
    root = Path(args["repo_root"]).resolve(strict=True)
    board = Path(args["board_path"]).resolve(strict=True)
    if not board.is_relative_to(root) or not board.is_file():
        raise ValueError("Use the synchronized PCB inside its hardware repository")
    repo = HardwareRepo(root)
    owner = "savepoint-" + uuid.uuid4().hex
    with _acquire:
        lease = repo.acquire_lock(board, owner, reason="Checkpoint and CI")
    result = {}
    try:
        status = repo.status(board)
        head = status["head_commit_id"]
        if args["expected_head"] != (head or "unborn"):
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
            )
        )
        cid = record["commit_id"]
        parent = next(iter(record["parent_ids"]), None)
        target = settings["target"]
        result.update(
            commit_id=cid, parent_id=parent, created=not same, target=target, settings_blob=digest
        )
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
    finally:
        with _acquire:
            repo.release_lock(board, owner, lock_id=lease["lock_id"])
