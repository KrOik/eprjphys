"""Content-addressed Hardware VCS repository engine (`HardwareRepo`).

Implements a self-contained local Hardware VCS under `<root>/.eprjphys/`:
- DVC-style content-addressed object store (`objects/sha256/<2>/<62>`) with
  SHA-256 verification on every read and byte-exact checkout/restore.
- Git-style commits, branches (`refs/heads/*`), protected release tags (`refs/tags/*`),
  and `HEAD` pointer.
- Apache SVN-style pessimistic lock leases (`locks.json`, in `store_locks.py`).
- OpenROAD-style append-only QoR metric ledger (`ledger.jsonl`, in `store_ledger.py`)
  and lightweight What-If experiment tracker (`experiments.json`).

Errors, atomic I/O, lock leases, and ledger/experiment operations live in sibling
`store_*` modules; every historical symbol stays importable from here.
"""

from __future__ import annotations

import contextlib
import copy
import fnmatch
import hashlib
import json
import posixpath
import shutil
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eprjphys.core.envelope import canonical_json
from eprjphys.core.file_lock import sidecar_write_lock
from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    current_vault_key,
    is_sealed_bytes,
    open_bytes,
    seal_bytes,
    vault_key_fingerprint,
)
from eprjphys.vcs.archive import (
    compute_file_sha256,
    extract_board_snapshot,
    materialized_board_path,
    read_board_bytes,
)
from eprjphys.vcs.store_errors import (
    EXPERIMENTS_SCHEMA_VERSION,
    LOCKS_SCHEMA_VERSION,
    REPO_SCHEMA_VERSION,
    REVIEW_BUNDLE_SCHEMA_VERSION,
    REVIEWS_SCHEMA_VERSION,
    IntegrityError,
    LockConflictError,
    ProtectedBranchError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)
from eprjphys.vcs.store_io import (
    _HEX_PREFIX_RE,
    _INVALID_REF_CHARS_RE,
    _SHA256_RE,
    _VALID_CHECK_STATUSES,
    _atomic_write_bytes,
    _atomic_write_json,
    _check_ref_path_collision,
    _pack_directory_zip_bytes,
    _parse_utc,
    _rename_with_retry,
    _safe_subpath,
    _scopes_conflict,
    _unpack_directory_zip_bytes,
    _utc_iso,
    _utc_now,
    _validate_ref_name,
    _validate_waiver,
)
from eprjphys.vcs.store_ledger import _HardwareRepoLedgerMixin
from eprjphys.vcs.store_locks import _HardwareRepoLocksMixin
from eprjphys.vcs.store_reviews import _HardwareRepoReviewsMixin

TRACKED = ("eprjphys.yaml", "eprjphys.yml", "power-intent.yaml")


def snapshot_yaml(repo: HardwareRepo) -> dict[str, str | None]:
    files: dict[str, str | None] = {}
    for name in TRACKED:
        path = repo.root_dir / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Invalid YAML path {name}")
        files[name] = (
            repo.put_blob(read_board_bytes(path, vault_key=repo._encryption_key()))
            if path.exists()
            else None
        )
    return files


class HardwareRepo(_HardwareRepoLocksMixin, _HardwareRepoLedgerMixin, _HardwareRepoReviewsMixin):
    """Content-addressed local Hardware VCS repository rooted at `<root_dir>/.eprjphys/`."""

    def __init__(self, root_dir: str | Path, *, vault_key: bytes | None = None) -> None:
        self._vault_key = vault_key
        self._config_cache: tuple[bytes, dict[str, Any]] | None = None
        self.root_dir: Path = Path(root_dir).resolve()
        self.vcs_dir: Path = self.root_dir / ".eprjphys"
        self.objects_dir: Path = self.vcs_dir / "objects" / "sha256"
        self.commits_dir: Path = self.vcs_dir / "commits"
        self.refs_heads_dir: Path = self.vcs_dir / "refs" / "heads"
        self.refs_tags_dir: Path = self.vcs_dir / "refs" / "tags"
        self.head_file: Path = self.vcs_dir / "HEAD"
        self.config_file: Path = self.vcs_dir / "config.json"
        self.locks_file: Path = self.vcs_dir / "locks.json"
        self.ledger_file: Path = self.vcs_dir / "ledger.jsonl"
        self.experiments_file: Path = self.vcs_dir / "experiments.json"
        self.tag_meta_file: Path = self.vcs_dir / "tag_metadata.json"
        self.reviews_file: Path = self.vcs_dir / "reviews.json"

    # ------------------------------------------------------------------
    # Repository lifecycle & internal helpers
    # ------------------------------------------------------------------

    def is_initialized(self) -> bool:
        return self.vcs_dir.is_dir() and self.head_file.is_file() and self.config_file.is_file()

    def _require_initialized(self) -> None:
        if not self.is_initialized():
            raise RepoNotInitializedError(self.root_dir)
        self._encryption_key()

    def _read_config(self) -> dict[str, Any]:
        raw = self.config_file.read_bytes()
        cached = self._config_cache
        if cached is not None and cached[0] == raw:
            return copy.deepcopy(cached[1])
        data = json.loads(raw.decode("utf-8-sig"))
        if isinstance(data, dict):
            self._config_cache = (raw, copy.deepcopy(data))
            return data
        return data

    def _encryption_key(self) -> bytes | None:
        config = self._read_config()
        if not config.get("encryption"):
            return None
        key = self._vault_key or current_vault_key()
        if config["encryption"] != "epv1" or config.get("key_fingerprint") != vault_key_fingerprint(
            key
        ):
            raise VcsError("Repository vault locked", error_code="VCS_VAULT_LOCKED")
        return key

    def init(self, default_branch: str = "main", *, encrypted: bool = False) -> dict[str, Any]:
        """Initialize `.eprjphys/` repository metadata (idempotent)."""
        branch = _validate_ref_name(default_branch, kind="branch")
        self._config_cache = None
        already = self.is_initialized()
        if self.config_file.exists() and self._encryption_key() is None and encrypted:
            raise VcsError(
                "Cannot encrypt an existing plain repository in place",
                error_code="VCS_VAULT_LOCKED",
            )

        self.objects_dir.mkdir(parents=True, exist_ok=True)
        self.commits_dir.mkdir(parents=True, exist_ok=True)
        self.refs_heads_dir.mkdir(parents=True, exist_ok=True)
        self.refs_tags_dir.mkdir(parents=True, exist_ok=True)

        if not self.config_file.is_file():
            _atomic_write_json(
                self.config_file,
                {
                    "schema_version": REPO_SCHEMA_VERSION,
                    "created_at_utc": _utc_iso(),
                    "default_branch": branch,
                    **(
                        {
                            "encryption": "epv1",
                            "key_fingerprint": vault_key_fingerprint(self._vault_key),
                        }
                        if encrypted
                        else {}
                    ),
                },
            )
            self._config_cache = None
        if not self.head_file.is_file():
            _atomic_write_bytes(self.head_file, f"ref: refs/heads/{branch}\n".encode())
        if not self.locks_file.is_file():
            with sidecar_write_lock(self.locks_file):
                if not self.locks_file.is_file():
                    _atomic_write_json(
                        self.locks_file,
                        {"schema_version": LOCKS_SCHEMA_VERSION, "locks": []},
                    )
        if not self.experiments_file.is_file():
            with sidecar_write_lock(self.experiments_file):
                if not self.experiments_file.is_file():
                    _atomic_write_json(
                        self.experiments_file,
                        {"schema_version": EXPERIMENTS_SCHEMA_VERSION, "experiments": []},
                    )
        if not self.tag_meta_file.is_file():
            _atomic_write_json(self.tag_meta_file, {})
        if not self.ledger_file.is_file():
            _atomic_write_bytes(self.ledger_file, b"")
        if not self.reviews_file.is_file():
            with sidecar_write_lock(self.reviews_file):
                if not self.reviews_file.is_file():
                    self._write_reviews_store_raw(
                        {"schema_version": REVIEWS_SCHEMA_VERSION, "pairs": {}}
                    )

        config = self._read_config()
        return {
            "initialized": True,
            "created": not already,
            "default_branch": str(config.get("default_branch", branch)),
            "branch": self.current_branch(),
            "head": self._try_resolve_head(),
        }

    def _object_path(self, sha256_hex: str) -> Path:
        digest = sha256_hex.strip().lower()
        if not _SHA256_RE.match(digest):
            raise IntegrityError(f"Invalid SHA-256 object ID: {sha256_hex!r}")
        return self.objects_dir / digest[:2] / digest[2:]

    def put_blob(self, data: bytes) -> str:
        """Store immutable bytes in the CAS (`objects/sha256/<2>/<62>`) and return SHA-256."""
        self._require_initialized()
        digest = hashlib.sha256(data).hexdigest()
        obj_path = self._object_path(digest)
        if obj_path.is_file():
            # Do not publish a new commit pointing at a damaged deduplicated object.
            self.get_blob(digest)
            return digest
        key = self._encryption_key()
        if key:
            data = seal_bytes(key, data, aad=f"vcs-blob:{digest}".encode())
        _atomic_write_bytes(obj_path, data)
        return digest

    def editor_blob(self, digest: str, *, working: bool = False) -> str | None:
        """Resolve a working binding or a legacy immutable source index by raw digest."""
        if not _SHA256_RE.fullmatch(digest):
            raise IntegrityError("Invalid editor source digest")
        folder = self.vcs_dir / "editor-sources"
        current = folder / "current.json"
        if working and current.is_file():
            binding = json.loads(current.read_bytes())
            if binding["source_sha256"] == digest:
                return binding["blob"]
        original = folder / (digest + ".json")
        return json.loads(original.read_bytes())["blob"] if original.is_file() else None

    def get_blob(self, sha256_hex: str) -> bytes:
        """Read bytes from the CAS and verify SHA-256 integrity."""
        self._require_initialized()
        digest = sha256_hex.strip().lower()
        obj_path = self._object_path(digest)
        if not obj_path.is_file():
            raise IntegrityError(f"CAS object missing: {digest}")
        data = obj_path.read_bytes()
        key = self._encryption_key()
        if key or (is_sealed_bytes(data) and hashlib.sha256(data).hexdigest() != digest):
            try:
                data = open_bytes(
                    key or self._vault_key or current_vault_key(),
                    data,
                    aad=f"vcs-blob:{digest}".encode(),
                )
            except VaultDecryptionError as exc:
                raise VcsError("Repository vault locked", error_code="VCS_VAULT_LOCKED") from exc
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise IntegrityError(
                f"CAS integrity failure for {digest}: actual SHA-256 is {actual}",
                details={"expected_sha256": digest, "actual_sha256": actual},
            )
        return data

    def has_blob(self, sha256_hex: str) -> bool:
        digest = sha256_hex.strip().lower()
        if not _SHA256_RE.match(digest):
            return False
        return (self.objects_dir / digest[:2] / digest[2:]).is_file()

    def _normalize_target(self, target: str | Path) -> str:
        if isinstance(target, Path):
            p = target
            if p.is_absolute():
                resolved = p.resolve()
                if resolved.is_relative_to(self.root_dir):
                    return resolved.relative_to(self.root_dir).as_posix()
                return resolved.name
            raw_str = p.as_posix()
        else:
            raw_str = str(target).strip()
            if not raw_str:
                raise VcsError("Target path must be non-empty.", error_code="VCS_INVALID_TARGET")
            p = Path(raw_str)
            if p.is_absolute():
                resolved = p.resolve()
                if resolved.is_relative_to(self.root_dir):
                    return resolved.relative_to(self.root_dir).as_posix()
                return resolved.name
            raw_str = raw_str.replace("\\", "/")

        while raw_str.startswith("./"):
            raw_str = raw_str[2:]
        norm = posixpath.normpath(raw_str.lstrip("/"))
        if norm in ("", "."):
            raise VcsError("Target path must be non-empty.", error_code="VCS_INVALID_TARGET")
        if norm == ".." or norm.startswith("../"):
            resolved = (self.root_dir / norm).resolve()
            if resolved.is_relative_to(self.root_dir):
                return resolved.relative_to(self.root_dir).as_posix()
            return resolved.name
        return norm

    def current_branch(self) -> str | None:
        """Return active branch name, or `None` when HEAD is detached."""
        self._require_initialized()
        raw = self.head_file.read_text(encoding="utf-8").strip()
        prefix = "ref: refs/heads/"
        if raw.startswith(prefix):
            return raw[len(prefix) :].strip()
        return None

    def _read_ref_file(self, ref_path: Path) -> str | None:
        if not ref_path.is_file():
            return None
        val = ref_path.read_text(encoding="utf-8").strip()
        return val or None

    def _try_resolve_head(self) -> str | None:
        if not self.head_file.is_file():
            return None
        raw = self.head_file.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        if raw.startswith("ref: "):
            rel_ref = raw[5:].strip()
            if not rel_ref.startswith("refs/"):
                return None
            ref_path = _safe_subpath(self.vcs_dir / "refs", rel_ref[len("refs/") :])
            if ref_path is None:
                return None
            return self._read_ref_file(ref_path)
        return raw

    def _load_commit_by_id(self, commit_id: str) -> dict[str, Any]:
        if (
            not commit_id
            or "\x00" in commit_id
            or "/" in commit_id
            or "\\" in commit_id
            or ".." in commit_id
        ):
            raise RefNotFoundError(commit_id, "invalid commit id")
        commit_path = (self.commits_dir / f"{commit_id}.json").resolve()
        if commit_path.parent != self.commits_dir.resolve() or not commit_path.is_file():
            raise RefNotFoundError(commit_id, "commit object not found")
        return json.loads(commit_path.read_text(encoding="utf-8"))

    def _resolve_ref_with_commit(self, ref: str) -> tuple[str, dict[str, Any]]:
        """Resolve *ref* to `(commit_id, commit_dict)` reading each commit JSON once."""
        self._require_initialized()
        raw = ref.strip()
        if not raw or "\x00" in raw or "\\" in raw:
            raise RefNotFoundError(ref, "empty or invalid ref")

        steps_back = 0
        base_ref = raw
        if "~" in raw:
            base_part, suffix = raw.rsplit("~", 1)
            if suffix.isdigit():
                base_ref = base_part
                steps_back = int(suffix)
            else:
                raise RefNotFoundError(ref, "invalid ancestry suffix")

        commit_id: str | None = None
        if base_ref == "HEAD":
            commit_id = self._try_resolve_head()
            if commit_id is None:
                raise RefNotFoundError("HEAD", "no commits yet")
        elif base_ref.startswith("refs/heads/"):
            ref_path = _safe_subpath(self.refs_heads_dir, base_ref[len("refs/heads/") :])
            if ref_path is not None:
                commit_id = self._read_ref_file(ref_path)
        elif base_ref.startswith("refs/tags/"):
            ref_path = _safe_subpath(self.refs_tags_dir, base_ref[len("refs/tags/") :])
            if ref_path is not None:
                commit_id = self._read_ref_file(ref_path)
        else:
            branch_cand = _safe_subpath(self.refs_heads_dir, base_ref)
            tag_cand = _safe_subpath(self.refs_tags_dir, base_ref)
            commit_cand = (
                _safe_subpath(self.commits_dir, f"{base_ref}.json")
                if "/" not in base_ref
                else None
            )
            if branch_cand is not None and branch_cand.is_file():
                commit_id = self._read_ref_file(branch_cand)
            elif tag_cand is not None and tag_cand.is_file():
                commit_id = self._read_ref_file(tag_cand)
            elif commit_cand is not None and commit_cand.is_file():
                commit_id = base_ref
            elif _HEX_PREFIX_RE.match(base_ref.lower()):
                prefix = base_ref.lower()
                matches = sorted(p.stem for p in self.commits_dir.glob(f"{prefix}*.json"))
                if len(matches) == 1:
                    commit_id = matches[0]
                elif len(matches) > 1:
                    raise RefNotFoundError(ref, f"ambiguous commit prefix ({len(matches)} matches)")

        if not commit_id:
            raise RefNotFoundError(ref)

        current = self._load_commit_by_id(commit_id)
        for _ in range(steps_back):
            parents = current.get("parent_ids") or []
            if not parents:
                raise RefNotFoundError(ref, "ancestry depth exceeds commit history")
            commit_id = str(parents[0])
            current = self._load_commit_by_id(commit_id)
        return commit_id, current

    def resolve_ref(self, ref: str) -> str:
        """Resolve `HEAD`, `HEAD~N`, branch name, tag name, or commit ID/prefix to commit ID."""
        commit_id, _ = self._resolve_ref_with_commit(ref)
        return commit_id

    def get_commit(self, ref: str = "HEAD") -> dict[str, Any]:
        """Return commit metadata dictionary for *ref*."""
        _, commit = self._resolve_ref_with_commit(ref)
        return commit

    def load_snapshot(self, ref: str = "HEAD") -> dict[str, Any]:
        """Load and verify the canonical board snapshot JSON for *ref*."""
        commit = self.get_commit(ref)
        blob_sha = str(commit["snapshot_blob"])
        raw = self.get_blob(blob_sha)
        try:
            snapshot = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IntegrityError(f"Corrupt snapshot JSON in blob {blob_sha}") from exc
        if not isinstance(snapshot, dict):
            raise IntegrityError(f"Snapshot blob {blob_sha} did not decode to a JSON object.")
        return snapshot

    # ------------------------------------------------------------------
    # Core VCS Operations: status, commit, log, branch, tag, checkout
    # ------------------------------------------------------------------

    def status(self, board_path: str | Path, *, snapshot_out=None) -> dict[str, Any]:
        """Inspect read-only working board status relative to HEAD and active locks."""
        self._require_initialized()
        target = Path(board_path)
        key = self._encryption_key()
        norm_target = self._normalize_target(target)
        head_id = self._try_resolve_head()
        branch = self.current_branch()

        active_locks = [
            lock for lock in self.list_locks(include_expired=False) if lock["target"] == norm_target
        ]

        if head_id is not None:
            head_commit = self._load_commit_by_id(head_id)
            source_sha256 = compute_file_sha256(target, vault_key=key)
            head_canonical = head_commit.get("canonical_sha256")
            if source_sha256 == head_commit.get("source_sha256") and head_canonical:
                return {
                    "initialized": True,
                    "branch": branch,
                    "head_commit_id": head_id,
                    "board_relpath": norm_target,
                    "source_sha256": source_sha256,
                    "canonical_sha256": head_canonical,
                    "head_source_sha256": head_commit.get("source_sha256"),
                    "head_canonical_sha256": head_canonical,
                    "state": "clean",
                    "raw_changed": False,
                    "canonical_changed": False,
                    "active_locks": active_locks,
                }

        with materialized_board_path(target, vault_key=key) as source:
            snapshot = extract_board_snapshot(source)
            if snapshot_out is not None:
                snapshot_out.update(snapshot)

        if head_id is None:
            return {
                "initialized": True,
                "branch": branch,
                "head_commit_id": None,
                "board_relpath": norm_target,
                "source_sha256": snapshot["source_sha256"],
                "canonical_sha256": snapshot["canonical_sha256"],
                "state": "untracked",
                "raw_changed": True,
                "canonical_changed": True,
                "active_locks": active_locks,
            }

        raw_changed = snapshot["source_sha256"] != head_commit.get("source_sha256")
        canonical_changed = snapshot["canonical_sha256"] != head_commit.get("canonical_sha256")
        if not raw_changed and not canonical_changed:
            state = "clean"
        elif raw_changed and not canonical_changed:
            state = "metadata_only_change"
        else:
            state = "modified"

        return {
            "initialized": True,
            "branch": branch,
            "head_commit_id": head_id,
            "board_relpath": norm_target,
            "source_sha256": snapshot["source_sha256"],
            "canonical_sha256": snapshot["canonical_sha256"],
            "head_source_sha256": head_commit.get("source_sha256"),
            "head_canonical_sha256": head_commit.get("canonical_sha256"),
            "state": state,
            "raw_changed": raw_changed,
            "canonical_changed": canonical_changed,
            "active_locks": active_locks,
        }

    def commit(
        self,
        board_path: str | Path,
        message: str,
        *,
        author: str = "engineer",
        owner: str | None = None,
        lock_token: str | None = None,
        require_lock: bool = False,
        metadata: dict[str, Any] | None = None,
        settings_blob: str | None = None,
        expected_source: str | None = None,
        editor_source_blob: str | None = None,
        board=None,
        precomputed_snapshot: dict[str, Any] | None = None,
        release_lock: bool = False,
    ) -> dict[str, Any]:
        """Snapshot and commit a board revision into the content-addressed store."""
        self._require_initialized()
        pending = self.config_file.parent / "editor-restore.json"
        if pending.exists():
            fence = json.loads(pending.read_bytes())
            if owner != "transaction-" + fence["transaction_id"] or not require_lock:
                raise VcsError(
                    "Reconcile the pending editor restore before committing.",
                    error_code="EDITOR_SYNC_PENDING",
                )
        clean_msg = message.strip()
        if not clean_msg:
            raise VcsError("Commit message must be non-empty.", error_code="VCS_EMPTY_MESSAGE")

        target = Path(board_path)
        if not target.exists():
            raise FileNotFoundError(f"Board path does not exist: {target}")

        norm_target = self._normalize_target(target)
        effective_owner = (owner or author).strip() or "engineer"
        head_id = self._try_resolve_head()
        head_source_sha = self._head_source_sha256_for_target(norm_target)

        # Verify lock lease & base drift against current HEAD before storing.
        matched_lock = self.verify_lock_for_write(
            norm_target,
            effective_owner,
            base_sha256=head_source_sha,
            lock_token=lock_token,
            require_lock=require_lock,
        )

        # Strictly read-only extraction and CAS blob storage.
        key = self._encryption_key()
        with materialized_board_path(target, vault_key=key) as source:
            snapshot = precomputed_snapshot
            if snapshot is None or source.is_dir():
                snapshot = (extract_board_snapshot(source) if board is None
                            else extract_board_snapshot(source, board=board))
            if source.is_dir():
                raw_bytes = _pack_directory_zip_bytes(source)
                raw_kind = "directory_zip"
            else:
                raw_bytes = source.read_bytes()
                raw_kind = "file"

        if expected_source is not None and snapshot["source_sha256"] != expected_source:
            raise VcsError("Board changed during snapshot.", error_code="STALE_BOARD")
        if settings_blob is not None:
            self.get_blob(settings_blob)
        raw_blob = self.put_blob(raw_bytes)
        if raw_kind == "file" and raw_blob != snapshot["source_sha256"]:
            raise VcsError("Board changed during snapshot.", error_code="STALE_BOARD")
        if key and raw_kind == "file":
            if not editor_source_blob:
                editor_source_blob = self.editor_blob(raw_blob, working=True)
            if editor_source_blob:
                self.get_blob(editor_source_blob).decode("utf-8")
        else:
            editor_source_blob = None
        snapshot_bytes = canonical_json(snapshot, assume_string_keys=True).encode("utf-8")
        snapshot_blob = self.put_blob(snapshot_bytes)

        branch = self.current_branch()
        parent_ids = [head_id] if head_id is not None else []
        timestamp_utc = _utc_iso()

        yaml_files = snapshot_yaml(self)
        if settings_blob is not None:
            saved = json.loads(self.get_blob(settings_blob))
            if "yaml_files" in saved and saved["yaml_files"] != yaml_files:
                raise VcsError("YAML changed during commit.", error_code="STALE_YAML")
        id_seed = {
            "yaml_files": yaml_files,
            "settings_blob": settings_blob,
            "parent_ids": parent_ids,
            "branch": branch,
            "timestamp_utc": timestamp_utc,
            "author": author.strip() or "engineer",
            "message": clean_msg,
            "board_relpath": norm_target,
            "source_sha256": snapshot["source_sha256"],
            "canonical_sha256": snapshot["canonical_sha256"],
            "snapshot_blob": snapshot_blob,
            "raw_blob": raw_blob,
        }
        if editor_source_blob:
            id_seed["editor_source_blob"] = editor_source_blob
        commit_id = hashlib.sha256(canonical_json(id_seed).encode("utf-8")).hexdigest()[:16]
        nonce = 0
        while (self.commits_dir / f"{commit_id}.json").exists():
            nonce += 1
            commit_id = hashlib.sha256(
                canonical_json({**id_seed, "nonce": nonce}).encode("utf-8")
            ).hexdigest()[:16]

        board_meta = snapshot["board_meta"]
        commit_record: dict[str, Any] = {
            "yaml_files": yaml_files,
            "commit_id": commit_id,
            "parent_ids": parent_ids,
            "branch": branch,
            "timestamp_utc": timestamp_utc,
            "author": author.strip() or "engineer",
            "message": clean_msg,
            "board_relpath": norm_target,
            "source_sha256": snapshot["source_sha256"],
            "canonical_sha256": snapshot["canonical_sha256"],
            "snapshot_blob": snapshot_blob,
            "raw_blob": raw_blob,
            "summary": {
                **({} if key else {"board_name": board_meta["name"]}),
                "source_format": snapshot["source_format"],
                "layer_count": board_meta["layer_count"],
                "component_count": board_meta["component_count"],
                "net_count": board_meta["net_count"],
                "track_count": board_meta["track_count"],
                "via_count": board_meta["via_count"],
                "pad_count": board_meta["pad_count"],
                "pour_count": board_meta["pour_count"],
                "raw_kind": raw_kind,
            },
            "checks": {},
            "metadata": (
                {
                    **(
                        {"repair_before_sha256": metadata["repair_before_sha256"]}
                        if _SHA256_RE.fullmatch(str(metadata.get("repair_before_sha256", "")))
                        else {}
                    ),
                    **{
                        k: str(metadata[k])
                        for k in ("reverts", "restored_from", "before_restore")
                        if _HEX_PREFIX_RE.fullmatch(str(metadata.get(k, "")))
                    },
                }
                if key and metadata
                else {}
                if key
                else dict(metadata or {})
            ),
        }

        if settings_blob is not None:
            commit_record["settings_blob"] = settings_blob
        if editor_source_blob:
            commit_record["editor_source_blob"] = editor_source_blob
        _atomic_write_json(self.commits_dir / f"{commit_id}.json", commit_record)
        if branch is not None:
            _atomic_write_bytes(self.refs_heads_dir / branch, f"{commit_id}\n".encode())
        else:
            _atomic_write_bytes(self.head_file, f"{commit_id}\n".encode())

        # Advance the active lock's base_sha256 to the newly committed revision so the
        # lock holder can continue editing and committing without releasing/re-acquiring,
        # or atomically release the caller's matched lock when release_lock=True.
        if matched_lock is not None:
            new_base_sha = snapshot["source_sha256"]
            matched_lock_id = matched_lock.get("lock_id")
            with sidecar_write_lock(self.locks_file):
                locks = self._read_locks_raw()
                if release_lock:
                    kept = [item for item in locks if item.get("lock_id") != matched_lock_id]
                    if len(kept) != len(locks):
                        self._write_locks_raw(kept)
                else:
                    updated = False
                    for item in locks:
                        if item.get("lock_id") == matched_lock_id:
                            item["base_sha256"] = new_base_sha
                            updated = True
                            break
                    if updated:
                        self._write_locks_raw(locks)

        return commit_record

    def log(self, ref: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Walk commit history newest-first from *ref* (default `HEAD`)."""
        self._require_initialized()
        max_items = max(0, int(limit))
        if max_items == 0:
            return []
        if ref is None:
            start_id = self._try_resolve_head()
            if start_id is None:
                return []
            first_commit: dict[str, Any] | None = None
        else:
            start_id, first_commit = self._resolve_ref_with_commit(ref)

        history: list[dict[str, Any]] = []
        visited: set[str] = set()
        cursor: str | None = start_id
        while cursor is not None and cursor not in visited and len(history) < max_items:
            visited.add(cursor)
            commit = (
                first_commit
                if (first_commit is not None and cursor == start_id)
                else self._load_commit_by_id(cursor)
            )
            history.append(commit)
            parents = commit.get("parent_ids") or []
            cursor = str(parents[0]) if parents else None
        return history

    def _load_protected_branch_patterns(
        self, *, manifest_path: str | Path | None = None
    ) -> list[str]:
        candidates: list[Path] = []
        if manifest_path is not None:
            candidates.append(Path(manifest_path))
        else:
            candidates.append(self.root_dir / "eprjphys.yaml")
            candidates.append(self.root_dir / "eprjphys.yml")
        for cand in candidates:
            if cand.is_file():
                with contextlib.suppress(Exception):
                    from eprjphys.vcs.manifest import load_manifest

                    manifest = load_manifest(cand)
                    return [
                        str(p).strip()
                        for p in manifest.project.protected_branches
                        if str(p).strip()
                    ]
        return []

    def matching_protected_pattern(
        self, branch: str, *, manifest_path: str | Path | None = None
    ) -> str | None:
        """Return first `project.protected_branches` fnmatch pattern matching *branch*."""
        clean = branch.strip()
        if not clean:
            return None
        for pattern in self._load_protected_branch_patterns(manifest_path=manifest_path):
            if fnmatch.fnmatchcase(clean, pattern):
                return pattern
        return None

    def is_protected_branch(self, branch: str, *, manifest_path: str | Path | None = None) -> bool:
        return self.matching_protected_pattern(branch, manifest_path=manifest_path) is not None

    def create_branch(
        self,
        name: str,
        start_ref: str | None = None,
        *,
        force: bool = False,
        manifest_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Create a new branch pointing at *start_ref* (default `HEAD`)."""
        self._require_initialized()
        branch = _validate_ref_name(name, kind="branch")
        ref_path = self.refs_heads_dir / branch
        _check_ref_path_collision(self.refs_heads_dir, ref_path, branch, kind="branch")
        if ref_path.exists():
            if not force:
                raise VcsError(f"Branch already exists: {branch!r}", error_code="VCS_BRANCH_EXISTS")
            matched_pat = self.matching_protected_pattern(branch, manifest_path=manifest_path)
            if matched_pat is not None:
                raise ProtectedBranchError(branch, matched_pat)

        if start_ref is not None:
            commit_id: str | None = self.resolve_ref(start_ref)
        else:
            commit_id = self._try_resolve_head()

        _atomic_write_bytes(ref_path, f"{commit_id}\n".encode() if commit_id else b"")
        return {"name": branch, "commit_id": commit_id}

    def delete_branch(
        self,
        name: str,
        *,
        manifest_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Delete an existing non-current, non-protected branch."""
        self._require_initialized()
        branch = _validate_ref_name(name, kind="branch")
        current = self.current_branch()
        if branch == current:
            raise VcsError(
                f"Cannot delete the currently checked-out branch: {branch!r}",
                error_code="VCS_CANNOT_DELETE_CURRENT_BRANCH",
            )
        matched_pat = self.matching_protected_pattern(branch, manifest_path=manifest_path)
        if matched_pat is not None:
            raise ProtectedBranchError(branch, matched_pat)
        ref_path = self.refs_heads_dir / branch
        if not ref_path.is_file():
            raise RefNotFoundError(branch, "branch does not exist")
        prev_commit = self._read_ref_file(ref_path)
        ref_path.unlink()
        cur = ref_path.parent
        heads_root = self.refs_heads_dir.resolve()
        while cur.resolve() != heads_root and cur.resolve().is_relative_to(heads_root):
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent
        return {"name": branch, "deleted": True, "previous_commit_id": prev_commit}

    def switch_branch(self, name: str) -> dict[str, Any]:
        """Switch `HEAD` to an existing branch."""
        self._require_initialized()
        branch = _validate_ref_name(name, kind="branch")
        ref_path = self.refs_heads_dir / branch
        current = self.current_branch()
        if not ref_path.is_file() and branch != current:
            raise RefNotFoundError(branch, "branch does not exist")

        with sidecar_write_lock(self.locks_file):
            if (self.config_file.parent / "editor-restore.json").exists() or any(
                str(item.get("owner", "")).startswith("transaction-") for item in self.list_locks()
            ):
                raise VcsError(
                    "Finish the active hardware transaction before switching.",
                    error_code="VCS_TRANSACTION_BUSY",
                )
            now = _utc_now()
            locks = self._read_locks_raw()
            prev_heads: dict[str, str | None] = {}
            for item in locks:
                if not self._is_lock_expired(item, now):
                    tgt = str(item.get("target") or "")
                    if tgt and tgt not in prev_heads:
                        prev_heads[tgt] = self._head_source_sha256_for_target(tgt)

            _atomic_write_bytes(self.head_file, f"ref: refs/heads/{branch}\n".encode())

            if prev_heads:
                updated = False
                for item in locks:
                    if self._is_lock_expired(item, now):
                        continue
                    tgt = str(item.get("target") or "")
                    lock_base = item.get("base_sha256")
                    if not tgt or not lock_base:
                        continue
                    prev_sha = prev_heads.get(tgt)
                    if prev_sha is None or lock_base == prev_sha:
                        new_sha = self._head_source_sha256_for_target(tgt)
                        if new_sha != lock_base:
                            item["base_sha256"] = new_sha
                            updated = True
                if updated:
                    self._write_locks_raw(locks)

        return {"branch": branch, "commit_id": self._read_ref_file(ref_path)}

    def list_branches(self) -> list[dict[str, Any]]:
        """List all branches sorted by name, including an unborn current branch."""
        self._require_initialized()
        current = self.current_branch()
        protected_patterns = self._load_protected_branch_patterns()
        branches: dict[str, str | None] = {}
        if self.refs_heads_dir.is_dir():
            for ref_file in sorted(self.refs_heads_dir.rglob("*")):
                if ref_file.is_file():
                    rel = ref_file.relative_to(self.refs_heads_dir).as_posix()
                    branches[rel] = self._read_ref_file(ref_file)
        if current is not None and current not in branches:
            branches[current] = None
        return [
            {
                "name": name,
                "commit_id": branches[name],
                "is_current": name == current,
                "is_protected": any(fnmatch.fnmatchcase(name, pat) for pat in protected_patterns),
            }
            for name in sorted(branches)
        ]

    def record_check_status(
        self,
        ref: str,
        check_name: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Attach or update a CI/verification check result on the commit resolved by *ref*."""
        self._require_initialized()
        clean_name = check_name.strip()
        if not clean_name:
            raise VcsError("check_name must be non-empty.", error_code="VCS_INVALID_CHECK")
        clean_status = status.strip().lower()
        if clean_status not in _VALID_CHECK_STATUSES:
            raise VcsError(
                f"Invalid check status {status!r}; expected one of {sorted(_VALID_CHECK_STATUSES)}",
                error_code="VCS_INVALID_CHECK_STATUS",
            )

        commit_id, commit = self._resolve_ref_with_commit(ref)
        checks = dict(commit.get("checks") or {})
        checks[clean_name] = {
            "status": clean_status,
            "updated_at_utc": _utc_iso(),
            "details": dict(details) if details is not None else {},
        }
        commit["checks"] = checks
        _atomic_write_json(self.commits_dir / f"{commit_id}.json", commit)
        return commit

    def _read_tag_meta(self) -> dict[str, dict[str, Any]]:
        if not self.tag_meta_file.is_file():
            return {}
        data = json.loads(self.tag_meta_file.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}

    def create_tag(
        self,
        name: str,
        ref: str = "HEAD",
        *,
        require_checks_passed: bool = False,
        required_checks: Sequence[str] | None = None,
        waiver: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create an immutable tag, enforcing optional CI check gates with audited waiver bypass."""
        self._require_initialized()
        tag = _validate_ref_name(name, kind="tag")
        tag_path = self.refs_tags_dir / tag
        _check_ref_path_collision(self.refs_tags_dir, tag_path, tag, kind="tag")
        if tag_path.exists():
            raise VcsError(f"Tag already exists: {tag!r}", error_code="VCS_TAG_EXISTS")

        commit_id, commit = self._resolve_ref_with_commit(ref)
        req_list = [c.strip() for c in (required_checks or ()) if c.strip()]
        gate_active = bool(require_checks_passed or req_list)

        checks_verified = False
        recorded_waiver: dict[str, Any] | None = None
        if gate_active:
            checks = commit.get("checks") or {}
            if req_list:
                missing = [c for c in req_list if c not in checks]
                failed = [c for c in req_list if c in checks and checks[c].get("status") != "pass"]
            else:
                if not checks:
                    missing = ["<any_check>"]
                    failed = []
                else:
                    missing = []
                    failed = sorted(
                        k
                        for k, v in checks.items()
                        if isinstance(v, dict) and v.get("status") != "pass"
                    )

            if missing or failed:
                waiver_ok, waiver_err = _validate_waiver(waiver)
                if not waiver_ok:
                    raise TagGateError(
                        f"Protected tag {tag!r} blocked on commit {commit_id}: "
                        f"missing={missing}, failed={failed}. {waiver_err}",
                        missing_checks=missing,
                        failed_checks=failed,
                    )
                assert waiver is not None
                recorded_waiver = {
                    "approved_by": str(waiver["approved_by"]).strip(),
                    "reason": str(waiver["reason"]).strip(),
                    "expires_on": waiver.get("expires_on"),
                    "waived_missing_checks": missing,
                    "waived_failed_checks": failed,
                    "recorded_at_utc": _utc_iso(),
                }
            else:
                checks_verified = True

        _atomic_write_bytes(tag_path, f"{commit_id}\n".encode())
        entry: dict[str, Any] = {
            "name": tag,
            "commit_id": commit_id,
            "created_at_utc": _utc_iso(),
            "checks_verified": checks_verified,
            "required_checks": req_list,
            "waiver": recorded_waiver,
        }
        all_meta = self._read_tag_meta()
        all_meta[tag] = entry
        _atomic_write_json(self.tag_meta_file, all_meta)
        return dict(entry)

    def list_tags(self) -> list[dict[str, Any]]:
        """List all tags sorted by name with commit IDs and gate/waiver metadata."""
        self._require_initialized()
        all_meta = self._read_tag_meta()
        out: list[dict[str, Any]] = []
        if self.refs_tags_dir.is_dir():
            for tag_file in sorted(self.refs_tags_dir.rglob("*")):
                if not tag_file.is_file():
                    continue
                tag_name = tag_file.relative_to(self.refs_tags_dir).as_posix()
                commit_id = self._read_ref_file(tag_file)
                meta = all_meta.get(tag_name, {})
                out.append(
                    {
                        "name": tag_name,
                        "commit_id": commit_id,
                        "created_at_utc": meta.get("created_at_utc"),
                        "checks_verified": bool(meta.get("checks_verified", False)),
                        "required_checks": list(meta.get("required_checks") or []),
                        "waiver": meta.get("waiver"),
                    }
                )
        return out

    def checkout(
        self, ref: str, output_path: str | Path, *, force: bool = False
    ) -> dict[str, Any]:
        """Restore the exact raw board bytes/directory for *ref* with SHA-256 verification."""
        self._require_initialized()
        commit = self.get_commit(ref)
        raw_blob = str(commit["raw_blob"])
        expected_source_sha = str(commit["source_sha256"])
        raw_kind = str((commit.get("summary") or {}).get("raw_kind") or "file")

        # `get_blob` already verifies CAS SHA-256 == `raw_blob`.
        raw_bytes = self.get_blob(raw_blob)
        dest = Path(output_path)
        resolved = dest.resolve()
        if (
            resolved.is_relative_to(self.vcs_dir)
            or resolved.is_relative_to(self.root_dir / ".git")
            or dest.is_symlink()
            or (raw_kind == "directory_zip" and self.vcs_dir.is_relative_to(resolved))
        ):
            raise VcsError(
                "Checkout cannot replace repository history.", error_code="VCS_INVALID_TARGET"
            )
        if not force and dest.exists() and resolved.is_relative_to(self.root_dir):
            head_id = self._try_resolve_head()
            if head_id is not None:
                head_commit = self._load_commit_by_id(head_id)
                head_board_relpath = head_commit.get("board_relpath")
                norm_dest = self._normalize_target(resolved)
                if head_board_relpath and norm_dest == head_board_relpath:
                    try:
                        cur_status = self.status(dest)
                    except Exception as exc:
                        cur_sha = compute_file_sha256(dest, vault_key=self._encryption_key())
                        if cur_sha != head_commit.get("source_sha256"):
                            raise VcsError(
                                "Working tree has uncommitted changes. "
                                "Commit or confirm overwrite before checkout.",
                                error_code="VCS_DIRTY_WORKING_TREE",
                                details={
                                    "board_relpath": norm_dest,
                                    "source_sha256": cur_sha,
                                    "head_commit_id": head_id,
                                },
                            ) from exc
                        raise
                    if cur_status.get("state") != "clean":
                        raise VcsError(
                            "Working tree has uncommitted changes. "
                            "Commit or confirm overwrite before checkout.",
                            error_code="VCS_DIRTY_WORKING_TREE",
                            details={
                                "board_relpath": norm_dest,
                                "state": cur_status.get("state"),
                                "source_sha256": cur_status.get("source_sha256"),
                                "head_commit_id": cur_status.get("head_commit_id"),
                            },
                        )
        if raw_kind == "file" and expected_source_sha != raw_blob:
            raise IntegrityError("Revision source digest does not match its raw file.")

        if raw_kind == "directory_zip":
            dest.parent.mkdir(parents=True, exist_ok=True)
            staging_dir = Path(
                tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".stage")
            )
            backup_dir: Path | None = None
            try:
                written = _unpack_directory_zip_bytes(raw_bytes, staging_dir)
                restored_sha = compute_file_sha256(staging_dir)
                if restored_sha != expected_source_sha:
                    raise IntegrityError(
                        f"Restored directory SHA-256 mismatch for commit {commit['commit_id']}: "
                        f"expected {expected_source_sha}, got {restored_sha}",
                        details={
                            "expected_sha256": expected_source_sha,
                            "actual_sha256": restored_sha,
                        },
                    )
                if dest.exists():
                    if dest.is_file() or dest.is_symlink():
                        raise VcsError(
                            "Cannot restore directory revision over non-directory path: "
                            f"{dest.name!r}",
                            error_code="VCS_INVALID_TARGET",
                        )
                    backup_dir = dest.parent / f".{dest.name}.{uuid.uuid4().hex[:8]}.bak"
                    _rename_with_retry(dest, backup_dir)
                try:
                    _rename_with_retry(staging_dir, dest)
                except Exception:
                    if backup_dir is not None and backup_dir.exists() and not dest.exists():
                        with contextlib.suppress(OSError):
                            _rename_with_retry(backup_dir, dest)
                    raise
                if backup_dir is not None and backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
            except Exception:
                if staging_dir.exists():
                    shutil.rmtree(staging_dir, ignore_errors=True)
                raise
        else:
            key = self._encryption_key()
            if key and dest.resolve().is_relative_to(self.root_dir):
                sealed = seal_bytes(
                    key, raw_bytes, aad=dest.name.encode(), context=b"managed-board"
                )
                _atomic_write_bytes(dest, sealed)
                with materialized_board_path(dest, vault_key=key) as source:
                    restored_sha = compute_file_sha256(source)
            else:
                _atomic_write_bytes(dest, raw_bytes)
                restored_sha = compute_file_sha256(dest)
            written = len(raw_bytes)
            if restored_sha != expected_source_sha or restored_sha != raw_blob:
                raise IntegrityError(
                    f"Restored file SHA-256 mismatch for commit {commit['commit_id']}: "
                    f"expected {expected_source_sha}, got {restored_sha}",
                    details={
                        "expected_sha256": expected_source_sha,
                        "actual_sha256": restored_sha,
                    },
                )

        return {
            "commit_id": commit["commit_id"],
            "output_path": str(dest),
            "source_sha256": restored_sha,
            "raw_blob": raw_blob,
            "raw_kind": raw_kind,
            "bytes_written": written,
            "verified": True,
        }


atomic_write_json = _atomic_write_json

__all__ = [
    "EXPERIMENTS_SCHEMA_VERSION",
    "LOCKS_SCHEMA_VERSION",
    "REPO_SCHEMA_VERSION",
    "REVIEWS_SCHEMA_VERSION",
    "REVIEW_BUNDLE_SCHEMA_VERSION",
    "TRACKED",
    "HardwareRepo",
    "IntegrityError",
    "LockConflictError",
    "ProtectedBranchError",
    "RefNotFoundError",
    "RepoNotInitializedError",
    "StaleBaseError",
    "TagGateError",
    "VcsError",
    "_HEX_PREFIX_RE",
    "_INVALID_REF_CHARS_RE",
    "_SHA256_RE",
    "_VALID_CHECK_STATUSES",
    "_atomic_write_bytes",
    "_atomic_write_json",
    "atomic_write_json",
    "_check_ref_path_collision",
    "_pack_directory_zip_bytes",
    "_parse_utc",
    "_rename_with_retry",
    "_safe_subpath",
    "_scopes_conflict",
    "_unpack_directory_zip_bytes",
    "_utc_iso",
    "_utc_now",
    "_validate_ref_name",
    "_validate_waiver",
    "snapshot_yaml",
]
