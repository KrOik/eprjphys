"""Versioned policy, exact YAML snapshots and editor hand-off for hardware transactions."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import weakref
import zipfile
from collections import Counter
from pathlib import Path
from threading import Lock, RLock
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictBool

from eprjphys.core.envelope import canonical_json
from eprjphys.core.vault_crypto import seal_bytes
from eprjphys.core.zip_guard import (
    ZipBombError,
    ZipByteBudget,
    read_guarded_zip_member,
)
from eprjphys.core.zip_guard import (
    check_zip_archive_metadata as _check_zip_archive_metadata,
)
from eprjphys.core.zip_guard import (
    validate_zip_member as _validate_zip_member,
)
from eprjphys.vcs.archive import extract_board_snapshot, read_board_bytes
from eprjphys.vcs.store import TRACKED, _atomic_write_bytes, _atomic_write_json

POLICY_FILE = "eprjphys-transaction.yaml"
workspace_lock = RLock()


class _WorkspaceLock:
    """Weak-referenceable reentrant lock wrapper for per-workspace serialization."""

    __slots__ = ("_lock", "__weakref__")

    def __init__(self) -> None:
        self._lock = RLock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> bool:
        return self._lock.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self._lock.release()


_WORKSPACE_LOCKS_GUARD = Lock()
_WORKSPACE_LOCKS: weakref.WeakValueDictionary[str, _WorkspaceLock] = weakref.WeakValueDictionary()


def workspace_lock_for(repo_root: str | Path) -> _WorkspaceLock:
    """Return a reentrant lock keyed by the canonical resolved workspace root."""
    key = os.path.normcase(str(Path(repo_root).resolve()))
    with _WORKSPACE_LOCKS_GUARD:
        lock = _WORKSPACE_LOCKS.get(key)
        if lock is None:
            lock = _WorkspaceLock()
            _WORKSPACE_LOCKS[key] = lock
        return lock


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
        content = yaml.safe_dump(policy.model_dump(), sort_keys=False).encode("utf-8")
        _atomic_write_bytes(path, content)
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


def _pour_edges(row):
    """EasyEDA can reverse or rotate a closed contour and regenerate its short ID."""
    points = row["points"]
    if len(points) > 1 and points[0] == points[-1]:
        points = points[:-1]
    edges = sorted(sorted((a, b)) for a, b in zip(points, points[1:] + points[:1], strict=True))
    return {**{k: v for k, v in row.items() if k not in {"id", "points"}}, "edges": edges}


def _engineering_fingerprint(snapshot: dict, *, confirmed_rebuild: bool = False) -> str:
    """Hash canonical engineering content while ignoring volatile record-count churn."""
    meta = snapshot.get("board_meta") or {}
    stable_meta = {
        k: meta.get(k)
        for k in (
            "layer_count",
            "bbox_mm",
            "width_mm",
            "height_mm",
            "track_count",
            "via_count",
            "pad_count",
            "pour_count",
            "component_count",
            "net_count",
        )
    }
    geometry = snapshot.get("geometry")
    if isinstance(geometry, dict) and geometry.get("pours"):
        pours = sorted((_pour_edges(row) for row in geometry["pours"]), key=canonical_json)
        if confirmed_rebuild and stable_meta["pour_count"] == len(pours):
            # The archive de-duplicates identical point sequences. Rotating a rebuilt
            # fill can leave the same ring represented by both declaration and fill.
            # Collapse only exact matches after native records and approval agree.
            pours = [row for i, row in enumerate(pours) if i == 0 or row != pours[i - 1]]
            stable_meta["pour_count"] = len(pours)
        geometry = {**geometry, "pours": pours}
    payload = {
        "board_meta": stable_meta,
        "stackup": snapshot.get("stackup"),
        "bom": snapshot.get("bom"),
        "netlist": snapshot.get("netlist"),
        "geometry": geometry,
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _canonical_matches_target(
    repo, board, data, fence, *, transaction_id: str | None = None, verified_source=False,
    confirmed_rebuild: bool = False,
):
    """Accept post-restore re-exports whose canonical board snapshot matches target."""
    head_id = repo._try_resolve_head()
    if not head_id:
        return False
    try:
        head_commit = repo.get_commit(head_id)
        if head_commit.get("source_sha256") != fence.get("to_sha"):
            return False
        target_canonical = head_commit.get("canonical_sha256")
        if not target_canonical:
            return False
        tx_confirmed = verified_source or bool(
            transaction_id and transaction_id == fence.get("transaction_id")
        )
        target_snap = None
        if not tx_confirmed:
            reverts_id = (head_commit.get("metadata") or {}).get("reverts")
            if not reverts_id and head_commit.get("parent_ids"):
                reverts_id = head_commit["parent_ids"][0]
            if reverts_id:
                from_commit = repo.get_commit(reverts_id)
                if (
                    from_commit.get("source_sha256") == fence.get("from_sha")
                    and from_commit.get("canonical_sha256") == target_canonical
                ):
                    # Cannot distinguish from_sha vs to_sha by canonical snapshot alone
                    # without an explicit matching restore transaction_id.
                    return False
        with tempfile.TemporaryDirectory(prefix="eprjphys_fence_") as folder:
            tmp = Path(folder) / board.name
            tmp.write_bytes(data)
            snap = extract_board_snapshot(tmp)
        if snap.get("canonical_sha256") == target_canonical:
            return True
        target_snap = repo.load_snapshot(head_id)
        if not tx_confirmed:
            reverts_id = (head_commit.get("metadata") or {}).get("reverts")
            if not reverts_id and head_commit.get("parent_ids"):
                reverts_id = head_commit["parent_ids"][0]
            if reverts_id:
                from_commit = repo.get_commit(reverts_id)
                if from_commit.get("source_sha256") == fence.get("from_sha"):
                    from_snap = repo.load_snapshot(reverts_id)
                    if _engineering_fingerprint(from_snap) == _engineering_fingerprint(target_snap):
                        return False
        return _engineering_fingerprint(snap, confirmed_rebuild=confirmed_rebuild) == (
            _engineering_fingerprint(target_snap, confirmed_rebuild=confirmed_rebuild)
        )
    except Exception:
        return False


def acknowledge_restore(repo, *, export_digest=None, editor_blob=None):
    """Persist a receipt before releasing the fence so that a lost response can be retried."""
    pending = read_fence(repo)
    if pending:
        _atomic_write_json(
            repo.vcs_dir / "editor-verified.json",
            {**pending, "head": repo._try_resolve_head(), "export_digest": export_digest,
             "verified_editor_blob": editor_blob},
        )
        fence_path(repo).unlink()


def verified_reexport(repo, head, digest: bytes) -> bool:
    """Reuse a verified host serialization only while the same revision is checked out."""
    path = repo.vcs_dir / "editor-verified.json"
    if not path.is_file():
        return False
    proof = json.loads(path.read_bytes())
    return (proof.get("head") == head["commit_id"]
            and proof.get("to_sha") == head["source_sha256"]
            and proof.get("export_digest") == digest.hex())


def guard_upload(
    repo, board, data, digest, *, transaction_id: str | None = None,
    document_uuid: str | None = None, source: str | None = None,
    accepted_copper: str | None = None,
):
    """Reject stale re-exports before any managed workspace file is touched."""
    fence = read_fence(repo)
    if not fence and transaction_id:
        receipt = repo.vcs_dir / "editor-verified.json"
        fence = json.loads(receipt.read_bytes()) if receipt.is_file() else None
        if not fence or fence.get("head") != repo._try_resolve_head():
            raise ValueError("Expired editor restore transaction")
    if not fence:
        return False
    key = repo._encryption_key()
    if board.name != fence["board"] or not board.is_file():
        raise ValueError(
            "EDITOR_SYNC_PENDING: reopen or restore the target revision before syncing"
        )
    board_bytes = read_board_bytes(board, vault_key=key)
    if hashlib.sha256(board_bytes).hexdigest() != fence["to_sha"]:
        raise ValueError(
            "EDITOR_SYNC_PENDING: reopen or restore the target revision before syncing"
        )
    if transaction_id and transaction_id != fence.get("transaction_id"):
        raise ValueError("EDITOR_SYNC_PENDING: restore transaction changed")
    old, new = fence.get("from_editor_blob"), fence.get("to_editor_blob")
    pinned = repo.get_blob(new).decode() if new and source else None
    verified_source = bool(pinned and same_pcb_source(source, pinned))
    rebuilt = False
    if accepted_copper:
        # The panel confirms the specific preview. A normal read, a force flag
        # or a different post-save source must not acknowledge a copper change.
        preview = (rebuilt_copper_summary(pinned, source)
                   if transaction_id and pinned and not verified_source else None)
        if not preview or preview["digest"] != accepted_copper:
            raise ValueError("EDITOR_SYNC_PENDING: 覆铜或恢复目标已变化，请重新核对。")
        verified_source = rebuilt = True
    if pinned and not verified_source and _pcb_records(pinned):
        raise ValueError(
            "EDITOR_SYNC_PENDING: verify the restored editor source: "
            + _record_differences(pinned, source)
        )
    if old and new and old != new:
        incoming_blob = hashlib.sha256(source.encode()).hexdigest() if source else None
        ambiguous = incoming_blob == old or fence["from_sha"] == fence["to_sha"]
        if ambiguous and incoming_blob != new and not verified_source:
            raise ValueError("EDITOR_SYNC_PENDING: verify the restored editor source")
    if not rebuilt and (data == board_bytes or digest(data) == digest(board_bytes)):
        return True
    # Native records retain text, rules and other edits not covered by geometry/BOM.
    target_source = extract_pcb_document_source(board_bytes, document_uuid=document_uuid)
    incoming = extract_pcb_document_source(data, document_uuid=document_uuid)
    # The installed EDA re-exports its own editVersion even after loading a
    # target saved by another build. Never accept the old ZIP on geometry
    # alone: require this transaction, its pinned editor source and both PCBs.
    if hashlib.sha256(data).hexdigest() == fence["from_sha"] and not (
        transaction_id and verified_source and incoming and target_source
    ):
        raise ValueError("EDITOR_SYNC_PENDING: stale pre-restore upload")
    native_match = bool(verified_source and target_source and incoming and
                        _verified_native_export(target_source, incoming, source, rebuilt=rebuilt))
    if rebuilt and not native_match:
        raise ValueError("EDITOR_SYNC_PENDING: 保存的 PCB 与已确认的重建结果不一致。")
    if target_source and not native_match and (
        not incoming or not same_pcb_source(incoming, target_source)
    ):
        raise ValueError(
            "EDITOR_SYNC_PENDING: exported PCB records differ from target: "
            + _record_differences(target_source, incoming)
        )
    if not _canonical_matches_target(
        repo, board, data, fence, transaction_id=transaction_id, verified_source=native_match,
        confirmed_rebuild=rebuilt and native_match,
    ):
        raise ValueError(
            "EDITOR_SYNC_PENDING: reopen or restore the target revision before syncing"
        )
    return True


def capture_source(repo, board, source, *, canonical_digest: bytes | None = None):
    key = repo._encryption_key()
    if not isinstance(source, str) or not source.strip() or not key:
        return
    data = read_board_bytes(board, vault_key=key)
    digest = hashlib.sha256(data).hexdigest()
    blob_id = repo.put_blob(source.encode())
    sources_dir = repo.config_file.parent / "editor-sources"
    # Old commits only have a raw/canonical index. Preserve the original mapping;
    # new commits pin the exact working source independently, even for identical ZIPs.
    original = sources_dir / (digest + ".json")
    if not original.exists():
        _atomic_write_json(original, {"blob": blob_id})
    if isinstance(canonical_digest, (bytes, bytearray)) and canonical_digest:
        alias = sources_dir / ("canon-" + bytes(canonical_digest).hex() + ".json")
        if not alias.exists():
            _atomic_write_json(alias, {"blob": blob_id})
    _atomic_write_json(sources_dir / "current.json", {"source_sha256": digest, "blob": blob_id})
    return blob_id


def stable_pcb_headers(data: bytes, pcb_id: str) -> bytes:
    """Normalize only PCB session rows for VCS. Keep all other ZIP member data exact."""
    lines = data.splitlines(keepends=True)
    active_pcb = False
    for index, line in enumerate(lines):
        if b'"DOCHEAD"' not in line and b'"ACTIVE_LAYER"' not in line:
            continue
        try:
            header, _, payload = line.partition(b"||")
            record = json.loads(header)
            if not isinstance(record, dict):
                continue
            if active_pcb and record.get("type") == "ACTIVE_LAYER":
                lines[index] = b""
                continue
            if record.get("type") != "DOCHEAD":
                continue
            active_pcb = False
            fields = json.loads(payload.strip().removesuffix(b"|"))
            if (not isinstance(fields, dict) or fields.get("docType") != "PCB"
                    or str(fields.get("uuid")).lower() != pcb_id):
                continue
            active_pcb = True
            record.pop("ticket", None)
            for key in _DOCHEAD_SESSION_KEYS:
                fields.pop(key, None)
            lines[index] = (canonical_json([record, fields]) + "\n").encode()
        except ValueError:
            continue
    return b"".join(lines)


_DOCHEAD_SESSION_KEYS = (
    "client", "version", "editVersion", "updateTime", "update_time", "lastModified", "timestamp",
    "editorVersion",
)


def _fill_coordinate(value):
    if isinstance(value, list):
        return [_fill_coordinate(item) for item in value]
    return round(value, 6) if isinstance(value, float) else value


def _pcb_records(text: str):
    """Compare EasyEDA native header||payload| records without rewriting the original."""
    result = []
    for line in text.lstrip("\ufeff").splitlines():
        if not line.strip():
            continue
        header, sep, payload = line.partition("||")
        if not sep:
            return None
        try:
            record = json.loads(header)
            if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                return None
            kind = record["type"].upper()
            if kind in {
                "CANVAS", "VIEWPORT", "ACTIVE_LAYER", "THUMBNAIL", "HISTORY", "UNDO", "REDO"
            }:
                continue
            payload = payload.strip().removesuffix("|")
            fields = json.loads(payload) if payload else None
        except ValueError:
            return None
        record.pop("ticket", None)
        record.pop("firstTicket", None)
        # Rebuilding copper issues fresh child IDs and perturbs floating-point
        # path coordinates. Preserve the owning primitive, nets and actual paths.
        if kind in {"POURED", "LAYER_FILL"} and isinstance(fields, dict):
            fills = fields.get("pourFill" if kind == "POURED" else "fill")
            for fill in fills if isinstance(fills, list) else ():
                if not isinstance(fill, dict) or not isinstance(fill.get("path"), list):
                    continue
                if re.fullmatch("[0-9a-fA-F]{16}", str(fill.get("id"))):
                    del fill["id"]
                fill["path"] = _fill_coordinate(fill["path"])
        # Match WorkbenchBridge.sameEditorSource. These are regenerated by the
        # editor even on a read-only export. Keep the document ID and PCB fields.
        if kind == "DOCHEAD" and isinstance(fields, dict):
            for key in _DOCHEAD_SESSION_KEYS:
                fields.pop(key, None)
        for key in ("updateTime", "update_time", "lastModified", "timestamp", "editorVersion"):
            record.pop(key, None)
            if kind in {"META", "HEAD"} and isinstance(fields, dict):
                fields.pop(key, None)
        result.append((record, fields))
    return result or None


def _keyed_pcb(records):
    """Only reorder independent, uniquely identified records in one PCB."""
    if not records or records[0][0].get("type") != "DOCHEAD":
        return None
    doc = records[0][1]
    if not isinstance(doc, dict) or doc.get("docType") != "PCB" or not doc.get("uuid"):
        return None
    result = {("DOCHEAD", ""): records[0]}
    for header, fields in records[1:]:
        if header["type"] == "DOCHEAD" or not isinstance(header.get("id"), str):
            return None
        key = (header["type"], header["id"])
        if key in result:
            return None
        result[key] = (header, fields)
    return result


def same_pcb_source(left: str, right: str) -> bool:
    if left.replace("\r\n", "\n").rstrip() == right.replace("\r\n", "\n").rstrip():
        return True
    records = _pcb_records(left)
    other = _pcb_records(right)
    if not records or not other:
        return False
    if records == other:
        return True
    indexed = _keyed_pcb(records)
    return indexed is not None and indexed == _keyed_pcb(other)


def _fill_contours(kind, fields):
    """Decode only closed generated outlines. The general importer skips unknown tokens."""
    from shapely.geometry import Polygon

    from eprjphys.adapters.jlc_eprj3 import parse_path_list as _parse_path_list

    paths = fields["path"]
    if not isinstance(paths, list) or not paths:
        raise ValueError("Missing fill")
    for path in paths:
        if not isinstance(path, list) or len(path) < 6 or path[:2] != path[-2:]:
            raise ValueError("Open fill")
        i = 0
        while i < len(path):
            if i and path[i] == "L":
                i += 1
            count = 2
            if i and i < len(path) and path[i] == "ARC":
                i += 1
                count = 3
            if i + count > len(path) or not all(
                type(n) in (int, float) and math.isfinite(n) for n in path[i:i + count]
            ):
                raise ValueError("Invalid fill token")
            i += count
    poured = kind == "POURED"
    rings = _parse_path_list(paths, 10 if poured else 1, 0.00001,
                             arc_angle_scale=1 if poured else 0.1)
    if len(rings) != len(paths):
        raise ValueError("Incomplete fill")
    return [(p.bounds, p) for p in map(Polygon, rings)]


def _fill_groups(kind, children):
    groups = {}
    for child in children:
        attrs = dict(child)
        if re.fullmatch(r"e\d+", str(attrs.get("id"))):
            del attrs["id"]
        if kind == "LAYER_FILL" and type(attrs.get("zIndex")) is int:
            del attrs["zIndex"]
        del attrs["path"]
        shapes = _fill_contours(kind, child)
        groups.setdefault((canonical_json(attrs), len(shapes)), []).append(shapes)
    return groups


def _bounds_delta(a, b):
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def rebuilt_copper_summary(target: str, source: str) -> dict | None:
    """Preview a host rebuild for explicit confirmation, never general PCB equality."""
    from shapely import make_valid
    from shapely.errors import GEOSException

    before, after = (_keyed_pcb(_pcb_records(text)) for text in (target, source))
    if not before or not after or before.keys() != after.keys():
        return None
    count, area = 0, 0.0
    try:
        for key, (header, fields) in before.items():
            if before[key] == after[key]:
                continue
            kind = key[0]
            field = {"POURED": "pourFill", "LAYER_FILL": "fill"}.get(kind)
            if not field or header != after[key][0]:
                return None
            left, right = dict(fields), dict(after[key][1])
            old, new = left.pop(field), right.pop(field)
            if (left != right or not isinstance(old, list) or not isinstance(new, list)
                    or not old or len(old) != len(new)):
                return None
            candidates = _fill_groups(kind, new)
            for attrs, groups in _fill_groups(kind, old).items():
                pool = candidates.get(attrs)
                if not pool or len(pool) != len(groups):
                    return None
                for rings in groups:
                    # The editor can reorder both fill children and rings, and
                    # split arcs. Match within the same owner, net and layer.
                    first = rings[0][0]
                    idx = min(range(len(pool)), key=lambda i: min(
                        _bounds_delta(first, bounds) for bounds, _ in pool[i]
                    ))
                    remaining = pool.pop(idx)
                    for bounds, poly in rings:
                        drift, pos = min((_bounds_delta(bounds, box), i)
                                         for i, (box, _) in enumerate(remaining))
                        if drift > 0.002:  # mm
                            return None
                        a, b = make_valid(poly), make_valid(remaining.pop(pos)[1])
                        delta = a.symmetric_difference(b).area
                        if not (a.area > 0 and b.area > 0 and delta <= 0.001 * a.area):
                            return None
                        count += 1
                        area += delta
    except (KeyError, ValueError, TypeError, ArithmeticError, GEOSException):
        return None
    if not count:
        return None
    stamp = hashlib.sha256(canonical_json([after[k] for k in sorted(after)]).encode()).hexdigest()
    return {"contours": count, "difference_mm2": area, "digest": stamp}


def _verified_native_export(target: str, incoming: str, editor: str, *, rebuilt=False) -> bool:
    """A saved record must match the original archive or the verified live PCB.

    A native import materializes implicit defaults, drops redundant hidden
    Footprint attributes and emits empty rule tombstones. It does not grant
    permission to change arbitrary records, even for a confirmed overwrite.
    """
    original, saved, live = (_keyed_pcb(_pcb_records(text))
                             for text in (target, incoming, editor))
    if not original or not saved or not live:
        return False
    doc = ("DOCHEAD", "")
    if saved[doc][1]["uuid"] != live[doc][1]["uuid"] or saved[doc] != original[doc]:
        return False
    fills = {"POURED", "LAYER_FILL"}
    if rebuilt and {k for k in saved if k[0] in fills} != {k for k in live if k[0] in fills}:
        return False
    for key in original.keys() | saved.keys():
        kind, _ = key
        if kind == "ELE_PLACEHOLDER":
            continue
        if original.get(key) == saved.get(key) and not (rebuilt and kind in fills):
            continue
        if key not in saved:
            attrs = original[key][1]
            if (kind == "ATTR" and key not in live and isinstance(attrs, dict)
                    and attrs.get("key") == "Footprint" and attrs.get("keyVisible") is False
                    and attrs.get("valueVisible") is False
                    and ("COMPONENT", attrs.get("parentId")) in live):
                continue
            return False
        if kind == "RULE_SELECTOR" and key not in original and saved[key][1] is None:
            continue
        if key not in original and key not in live:
            # EasyEDA materializes these implicit defaults on the first save.
            if (kind == "PRIMITIVE" and saved[key][1] is None
                    and re.fullmatch(r'\["PRIMITIVE","ALL",\d+\]', key[1])):
                continue
            if (key == ("RULE", '["RULE","HEIGHT","height"]') and saved[key][1] == {
                "ruleState": "DEFAULT", "ruleContext": {"unit": "mil", "maxHeight": 0},
            }):
                continue
        if key not in live:
            return False
        if kind == "LAYER_FILL" and isinstance(live[key][1], dict):
            for fill in live[key][1].get("fill", []):
                if fill.get("fillStyle") == "PLANE":
                    del fill["fillStyle"]
        if saved[key] != live[key]:
            return False
    return True


def _record_differences(target: str, actual: str | None) -> str:
    """Explain a rejected round-trip without exposing board text, values or IDs."""
    expected = _pcb_records(target)
    received = _pcb_records(actual) if actual else None
    if not expected or not received:
        return "missing or invalid native records"
    if expected == received:
        return "match"
    before = {(h["type"], str(h.get("id"))): (h, v) for h, v in expected}
    after = {(h["type"], str(h.get("id"))): (h, v) for h, v in received}
    if len(before) != len(expected) or len(after) != len(received):
        return "duplicate record IDs"
    counts = Counter()
    for key in before.keys() | after.keys():
        kind = key[0]
        if key not in after or key not in before:
            counts[kind + (" removed" if key not in after else " added")] += 1
            continue
        for left, right in zip(before[key], after[key], strict=True):
            if left == right:
                continue
            if isinstance(left, dict) and isinstance(right, dict):
                for field in left.keys() | right.keys():
                    if field not in left or field not in right or left[field] != right[field]:
                        counts[kind + "." + field] += 1
            else:
                counts[kind] += 1
    if list(before) != list(after):
        counts["order"] += 1
    return ", ".join(f"{name} ({n})" for name, n in counts.most_common(24))


def editor_source_changed(repo, head, working_sha: str) -> bool:
    """Compare the live editor binding to the one stored with this revision."""
    if not repo._encryption_key():
        return False
    original = head.get("editor_source_blob") or repo.editor_blob(head["source_sha256"])
    if not original:
        return False
    working = repo.editor_blob(working_sha, working=True)
    if working == original:
        return False
    receipt = repo.vcs_dir / "editor-verified.json"
    if working and working_sha == head["source_sha256"] and receipt.is_file():
        proof = json.loads(receipt.read_bytes())
        accepted = proof.get("verified_editor_blob")
        if (accepted and proof.get("head") == head["commit_id"]
                and proof.get("to_sha") == working_sha and proof.get("to_editor_blob") == original
                and repo.has_blob(accepted)):
            original = accepted
    return not working or not same_pcb_source(
        repo.get_blob(original).decode(), repo.get_blob(working).decode()
    )


def managed_reexport(repo, board, head, status, *, document_uuid=None):
    """Confirm reserialization without relying on section counts or ZIP timestamps."""
    if not repo._encryption_key() or head["board_relpath"] != status["board_relpath"]:
        return False
    original = repo.get_blob(head["raw_blob"])
    current = read_board_bytes(board, vault_key=repo._encryption_key())
    old = extract_pcb_document_source(original, document_uuid=document_uuid)
    new = extract_pcb_document_source(current, document_uuid=document_uuid)
    if old and (not new or not same_pcb_source(old, new)):
        return False
    if not status["canonical_changed"]:
        return True
    if not old:
        return False
    snapshot = extract_board_snapshot(board, vault_key=repo._encryption_key())
    return _engineering_fingerprint(snapshot) == _engineering_fingerprint(
        repo.load_snapshot(head["commit_id"])
    )


def _dochead_pcb_uuid(text: str) -> tuple[bool, str | None]:
    """Return (is_pcb, uuid) from the first DOCHEAD line in an `.epcb2` source."""
    for line in text.splitlines()[:20]:
        if '"DOCHEAD"' not in line:
            continue
        sep = line.find("||")
        if sep <= 0:
            continue
        try:
            hdr = json.loads(line[:sep])
        except json.JSONDecodeError:
            continue
        if not isinstance(hdr, dict) or hdr.get("type") != "DOCHEAD":
            continue
        payload_raw = line[sep + 2 :].strip().rstrip("|")
        try:
            payload = json.loads(payload_raw)
        except json.JSONDecodeError:
            return False, None
        if isinstance(payload, dict) and str(payload.get("docType") or "").upper() == "PCB":
            return True, str(payload.get("uuid") or "").strip() or None
        return False, None
    return False, None


def _extract_pcb_section_from_epru(text: str, document_uuid: str | None = None) -> str | None:
    """Extract the PCB DOCHEAD section from a unified `.epru` text stream."""
    sections: list[tuple[str | None, list[str]]] = []
    current_uuid: str | None = None
    current_lines: list[str] | None = None
    for line in text.splitlines(keepends=True):
        if '"DOCHEAD"' in line:
            sep = line.find("||")
            if sep > 0:
                try:
                    hdr = json.loads(line[:sep])
                except json.JSONDecodeError:
                    hdr = None
                if isinstance(hdr, dict) and hdr.get("type") == "DOCHEAD":
                    if current_lines is not None:
                        sections.append((current_uuid, current_lines))
                        current_lines = None
                        current_uuid = None
                    payload_raw = line[sep + 2 :].strip().rstrip("|")
                    try:
                        payload = json.loads(payload_raw)
                    except json.JSONDecodeError:
                        payload = None
                    if (
                        isinstance(payload, dict)
                        and str(payload.get("docType") or "").upper() == "PCB"
                    ):
                        current_uuid = str(payload.get("uuid") or "").strip() or None
                        current_lines = [line]
                    continue
        if current_lines is not None:
            current_lines.append(line)
    if current_lines is not None:
        sections.append((current_uuid, current_lines))
    if not sections:
        return None
    if document_uuid:
        target_uid = document_uuid.strip().lower()
        for sec_uuid, lines in sections:
            if sec_uuid and sec_uuid.lower() == target_uid:
                return "".join(lines)
    if len(sections) == 1:
        return "".join(sections[0][1])
    return None


def extract_pcb_document_source(
    raw_bytes: bytes | None,
    *,
    document_uuid: str | None = None,
) -> str | None:
    """Extract the EasyEDA Pro PCB document source (`.epcb2` text) from an `.epro2`/`.epru` blob."""
    if not raw_bytes:
        return None
    if raw_bytes[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                infos = zf.infolist()
                for info in infos:
                    _validate_zip_member(info.filename)
                budget = ZipByteBudget()
                epcb_members = [
                    i
                    for i in infos
                    if not i.is_dir() and i.filename.lower().endswith(".epcb2")
                ]
                if epcb_members:
                    _check_zip_archive_metadata(epcb_members)
                    target_uid = (document_uuid or "").strip().lower()
                    if target_uid:
                        for info in epcb_members:
                            if Path(info.filename).stem.lower() == target_uid:
                                text = read_guarded_zip_member(zf, info, budget).decode("utf-8")
                                return text if text.strip() else None
                        for info in epcb_members:
                            text = read_guarded_zip_member(zf, info, budget).decode("utf-8")
                            is_pcb, uid = _dochead_pcb_uuid(text)
                            if is_pcb and uid and uid.lower() == target_uid:
                                return text if text.strip() else None
                    if len(epcb_members) == 1:
                        text = read_guarded_zip_member(zf, epcb_members[0], budget).decode("utf-8")
                        return text if text.strip() else None
                    return None
                epru_members = [
                    i
                    for i in infos
                    if not i.is_dir() and i.filename.lower().endswith(".epru")
                ]
                if epru_members:
                    primary = max(epru_members, key=lambda i: i.file_size)
                    _check_zip_archive_metadata([primary])
                    text = read_guarded_zip_member(zf, primary, budget).decode("utf-8")
                    extracted = _extract_pcb_section_from_epru(text, document_uuid=document_uuid)
                    return extracted if extracted and extracted.strip() else None
        except ZipBombError:
            raise
        except (zipfile.BadZipFile, UnicodeDecodeError, OSError, ValueError, KeyError):
            return None
        return None
    # Standalone `.epcb2` or `.epru` text payload
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    extracted = _extract_pcb_section_from_epru(text, document_uuid=document_uuid)
    return extracted if extracted and extracted.strip() else None


def editor_source(
    repo,
    sha,
    *,
    canonical_digest: bytes | None = None,
    raw_bytes: bytes | None = None,
    document_uuid: str | None = None,
    blob: str | None = None,
):
    if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
        raise ValueError("Invalid editor source identifier")
    if blob:
        return repo.get_blob(blob).decode("utf-8")
    sources_dir = repo.config_file.parent / "editor-sources"
    path = sources_dir / (sha + ".json")
    if not path.is_file() and isinstance(canonical_digest, (bytes, bytearray)) and canonical_digest:
        cand = sources_dir / ("canon-" + bytes(canonical_digest).hex() + ".json")
        if cand.is_file():
            path = cand
    if path.is_file():
        return repo.get_blob(json.loads(path.read_bytes())["blob"]).decode()
    blob_bytes = raw_bytes
    if blob_bytes is None and repo.has_blob(sha):
        blob_bytes = repo.get_blob(sha)
    extracted = extract_pcb_document_source(blob_bytes, document_uuid=document_uuid)
    if extracted is not None:
        return extracted
    raise ValueError("No bound editor source. Open the restored PCB and run workbench sync.")


def event(repo, txid, **fields):
    if (
        not isinstance(txid, str)
        or not txid.strip()
        or "\x00" in txid
        or "/" in txid
        or "\\" in txid
        or ".." in txid
    ):
        raise ValueError(f"Invalid transaction identifier: {txid!r}")
    tx_dir = (repo.config_file.parent / "transactions").resolve()
    path = (tx_dir / (txid + ".json")).resolve()
    if path.parent != tx_dir:
        raise ValueError(f"Invalid transaction identifier: {txid!r}")
    previous = json.loads(path.read_bytes()) if path.exists() else {}
    _atomic_write_json(path, {**previous, "version": 1, "transaction_id": txid, **fields})
