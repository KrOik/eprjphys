"""Versioned policy, exact YAML snapshots and editor hand-off for hardware transactions."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import RLock
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictBool

from eprjphys.core.vault_crypto import seal_bytes
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.store import TRACKED, _atomic_write_bytes, _atomic_write_json

POLICY_FILE = "eprjphys-transaction.yaml"
workspace_lock = RLock()


class TransactionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: Literal[1]
    on_ci_failure: Literal["revert", "keep"] = "revert"
    revalidate: StrictBool = True
    editor_sync: Literal["auto", "required"] = "auto"
    yaml_lifecycle: Literal["restore", "preserve"] = "restore"


def load_policy(root: Path) -> TransactionPolicy:
    path = root / POLICY_FILE
    if path.is_symlink():
        raise ValueError("Transaction policy must be a local file")
    if not path.exists():
        return TransactionPolicy(version=1)
    data = yaml.safe_load(path.read_bytes())
    if not isinstance(data, dict) or type(data.get("version")) is not int:
        raise ValueError("Transaction policy needs an integer version")
    return TransactionPolicy.model_validate(data)


def initialize(repo, branch):
    policy = load_policy(repo.root_dir)
    result = repo.init(default_branch=branch)
    path = repo.root_dir / POLICY_FILE
    if not path.exists():
        with path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(policy.model_dump(), stream, sort_keys=False)
    return {**result, "policy_path": str(path), "policy": policy.model_dump()}


def apply_yaml(repo, files):
    key = repo._encryption_key()
    for name in TRACKED:
        if name not in files:
            continue
        path = repo.root_dir / name
        if path.is_symlink():
            raise ValueError(f"Unsafe YAML path {name}")
        digest = files[name]
        if digest is None:
            path.unlink(missing_ok=True)
        else:
            data = repo.get_blob(digest)
            if key and name == "power-intent.yaml":
                data = seal_bytes(key, data, aad=name.encode(), context=b"managed-board")
            _atomic_write_bytes(path, data)


def fence_path(repo):
    return repo.config_file.parent / "editor-restore.json"


def read_fence(repo):
    path = fence_path(repo)
    return json.loads(path.read_bytes()) if path.exists() else None


def guard_upload(repo, board, data, digest):
    """Reject stale re-exports before any managed workspace file is touched."""
    fence = read_fence(repo)
    if not fence:
        return False
    if (
        board.name != fence["board"]
        or not board.is_file()
        or hashlib.sha256(read_board_bytes(board)).hexdigest() != fence["to_sha"]
        or digest(data) != digest(read_board_bytes(board))
    ):
        raise ValueError(
            "EDITOR_SYNC_PENDING: reopen or restore the target revision before syncing"
        )
    return True


def capture_source(repo, board, source):
    if not isinstance(source, str) or not source.strip() or not repo._encryption_key():
        return
    data = read_board_bytes(board)
    digest = hashlib.sha256(data).hexdigest()
    path = repo.config_file.parent / "editor-sources" / (digest + ".json")
    _atomic_write_json(path, {"blob": repo.put_blob(source.encode())})


def editor_source(repo, sha):
    if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
        raise ValueError("Invalid editor source identifier")
    path = repo.config_file.parent / "editor-sources" / (sha + ".json")
    if not path.is_file():
        raise ValueError("No bound editor source. Open the restored PCB and run workbench sync.")
    return repo.get_blob(json.loads(path.read_bytes())["blob"]).decode()


def event(repo, txid, **fields):
    path = repo.config_file.parent / "transactions" / (txid + ".json")
    previous = json.loads(path.read_bytes()) if path.exists() else {}
    _atomic_write_json(path, {**previous, "version": 1, "transaction_id": txid, **fields})
