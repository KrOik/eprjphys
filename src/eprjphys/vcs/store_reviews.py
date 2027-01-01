"""Spatial design review threads, ECN statuses, checklists, and signoff mixin (`reviews.json`)."""

from __future__ import annotations

import copy
import json
import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys.core.file_lock import sidecar_write_lock
from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    is_sealed_bytes,
    open_bytes,
    seal_bytes,
)
from eprjphys.vcs.store_errors import (
    REVIEW_BUNDLE_SCHEMA_VERSION,
    REVIEWS_SCHEMA_VERSION,
    VcsError,
)
from eprjphys.vcs.store_io import (
    _atomic_write_bytes,
    _atomic_write_json,
    _parse_utc,
    _utc_iso,
)

_REVIEWS_VAULT_AAD: bytes = b"vcs-reviews"
_VALID_PIN_STATUSES: frozenset[str] = frozenset({"open", "resolved"})
_VALID_ECN_STATUSES: frozenset[str] = frozenset({"pending", "approved", "needs_fix"})
_VALID_SIGNOFF_DECISIONS: frozenset[str] = frozenset({"approve", "request_changes"})
_EPOCH_ISO: str = "1970-01-01T00:00:00Z"

DEFAULT_REVIEW_CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "item_id": "chk_power_gnd",
        "label": "电源与地回流路径已核查",
    },
    {
        "item_id": "chk_bom_diff",
        "label": "BOM 与器件封装/位号变更已核对",
    },
    {
        "item_id": "chk_drc_clearance",
        "label": "间距、过孔与制造规范已确认",
    },
    {
        "item_id": "chk_silk_mech",
        "label": "丝印、极性标识与结构干涉已检查",
    },
)


def _normalize_hash(value: str, field_name: str) -> str:
    cleaned = str(value or "").strip().lower()
    if not cleaned or ":" in cleaned or any(ch.isspace() for ch in cleaned):
        raise VcsError(
            f"Invalid {field_name}: must be a non-empty hash string.",
            error_code="VCS_INVALID_REVIEW_HASH",
        )
    return cleaned


def _review_pair_key(
    base_canonical_sha256: str,
    head_canonical_sha256: str,
) -> tuple[str, str, str]:
    base_sha = _normalize_hash(base_canonical_sha256, "base_canonical_sha256")
    head_sha = _normalize_hash(head_canonical_sha256, "head_canonical_sha256")
    return base_sha, head_sha, f"{base_sha}:{head_sha}"


def _parse_ts_safe(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        return datetime(1970, 1, 1, tzinfo=UTC)
    try:
        return _parse_utc(value)
    except ValueError:
        return datetime(1970, 1, 1, tzinfo=UTC)


def _norm_ts(value: Any, *, fallback: str | None = None) -> str:
    if isinstance(value, str) and value.strip():
        try:
            return _utc_iso(_parse_utc(value))
        except ValueError:
            pass
    return fallback if fallback is not None else _utc_iso()


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def _clean_author(value: Any) -> str:
    s = str(value or "").strip()
    return s if s else "reviewer"


def _default_checklist_items() -> list[dict[str, Any]]:
    return [
        {
            "item_id": spec["item_id"],
            "label": spec["label"],
            "checked": False,
            "author": "",
            "updated_at_utc": _EPOCH_ISO,
        }
        for spec in DEFAULT_REVIEW_CHECKLIST
    ]


def _empty_review_record(base_sha: str, head_sha: str) -> dict[str, Any]:
    return {
        "base_canonical_sha256": base_sha,
        "head_canonical_sha256": head_sha,
        "pins": [],
        "ecn_statuses": {},
        "checklist": _default_checklist_items(),
        "signoffs": [],
        "updated_at_utc": _EPOCH_ISO,
    }


def _normalize_reply(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    body = str(raw.get("body") or "").strip()
    if not body:
        return None
    reply_id = _clean_opt_str(raw.get("reply_id")) or f"rep_{uuid.uuid4().hex[:16]}"
    return {
        "reply_id": reply_id,
        "author": _clean_author(raw.get("author")),
        "body": body,
        "created_at_utc": _norm_ts(raw.get("created_at_utc")),
    }


def _normalize_pin(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        x_mm = float(raw["x_mm"])
        y_mm = float(raw["y_mm"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(x_mm) and math.isfinite(y_mm)):
        return None
    status = str(raw.get("status") or "open").strip().lower()
    if status not in _VALID_PIN_STATUSES:
        status = "open"
    pin_id = _clean_opt_str(raw.get("pin_id")) or f"pin_{uuid.uuid4().hex[:16]}"
    created = _norm_ts(raw.get("created_at_utc"))
    updated = _norm_ts(raw.get("updated_at_utc"), fallback=created)
    replies_out: list[dict[str, Any]] = []
    seen_replies: set[str] = set()
    raw_replies = raw.get("replies")
    if isinstance(raw_replies, list):
        for r in raw_replies:
            if not isinstance(r, Mapping):
                continue
            nr = _normalize_reply(r)
            if nr and nr["reply_id"] not in seen_replies:
                seen_replies.add(nr["reply_id"])
                replies_out.append(nr)
    replies_out.sort(key=lambda r: (r["created_at_utc"], r["reply_id"]))
    return {
        "pin_id": pin_id,
        "x_mm": round(x_mm, 4),
        "y_mm": round(y_mm, 4),
        "ecn_id": _clean_opt_str(raw.get("ecn_id")),
        "refdes": _clean_opt_str(raw.get("refdes")),
        "layer": _clean_opt_str(raw.get("layer")),
        "status": status,
        "author": _clean_author(raw.get("author")),
        "body": str(raw.get("body") or "").strip(),
        "created_at_utc": created,
        "updated_at_utc": updated,
        "replies": replies_out,
    }


def _normalize_ecn_status(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    status = str(raw.get("status") or "pending").strip().lower()
    if status not in _VALID_ECN_STATUSES:
        return None
    return {
        "status": status,
        "author": _clean_author(raw.get("author")),
        "note": str(raw.get("note") or "").strip(),
        "updated_at_utc": _norm_ts(raw.get("updated_at_utc")),
    }


def _normalize_checklist_item(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    item_id = _clean_opt_str(raw.get("item_id"))
    if not item_id:
        return None
    label = str(raw.get("label") or item_id).strip()
    return {
        "item_id": item_id,
        "label": label,
        "checked": bool(raw.get("checked", False)),
        "author": str(raw.get("author") or "").strip(),
        "updated_at_utc": _norm_ts(raw.get("updated_at_utc"), fallback=_EPOCH_ISO),
    }


def _normalize_signoff(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    decision = str(raw.get("decision") or "").strip().lower()
    if decision not in _VALID_SIGNOFF_DECISIONS:
        return None
    signoff_id = _clean_opt_str(raw.get("signoff_id")) or f"sig_{uuid.uuid4().hex[:16]}"
    return {
        "signoff_id": signoff_id,
        "decision": decision,
        "author": _clean_author(raw.get("author")),
        "note": str(raw.get("note") or "").strip(),
        "unresolved_pins_count": max(0, int(raw.get("unresolved_pins_count", 0))),
        "checklist_completed": max(0, int(raw.get("checklist_completed", 0))),
        "checklist_total": max(0, int(raw.get("checklist_total", 0))),
        "created_at_utc": _norm_ts(raw.get("created_at_utc")),
    }


def _ensure_record_shape(record: Mapping[str, Any], base_sha: str, head_sha: str) -> dict[str, Any]:
    out = _empty_review_record(base_sha, head_sha)
    if isinstance(record.get("pins"), list):
        pins: list[dict[str, Any]] = []
        seen_pins: set[str] = set()
        for raw_pin in record["pins"]:
            if not isinstance(raw_pin, Mapping):
                continue
            npin = _normalize_pin(raw_pin)
            if npin and npin["pin_id"] not in seen_pins:
                seen_pins.add(npin["pin_id"])
                pins.append(npin)
        out["pins"] = pins
    if isinstance(record.get("ecn_statuses"), Mapping):
        ecn_map: dict[str, dict[str, Any]] = {}
        for eid, entry in record["ecn_statuses"].items():
            clean_eid = _clean_opt_str(eid)
            if not clean_eid or not isinstance(entry, Mapping):
                continue
            ne = _normalize_ecn_status(entry)
            if ne:
                ecn_map[clean_eid] = ne
        out["ecn_statuses"] = ecn_map
    if isinstance(record.get("checklist"), list):
        cl_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for raw_item in record["checklist"]:
            if not isinstance(raw_item, Mapping):
                continue
            ni = _normalize_checklist_item(raw_item)
            if ni and ni["item_id"] not in seen_ids:
                seen_ids.add(ni["item_id"])
                cl_items.append(ni)
        out["checklist"] = cl_items
    if isinstance(record.get("signoffs"), list):
        sigs: list[dict[str, Any]] = []
        seen_sigs: set[str] = set()
        for raw_sig in record["signoffs"]:
            if not isinstance(raw_sig, Mapping):
                continue
            ns = _normalize_signoff(raw_sig)
            if ns and ns["signoff_id"] not in seen_sigs:
                seen_sigs.add(ns["signoff_id"])
                sigs.append(ns)
        sigs.sort(key=lambda s: (s["created_at_utc"], s["signoff_id"]))
        out["signoffs"] = sigs
    out["updated_at_utc"] = _norm_ts(record.get("updated_at_utc"), fallback=_EPOCH_ISO)
    return out


class _HardwareRepoReviewsMixin:
    """Spatial review pins, ECN statuses, checklists, and signoff persistence (`reviews.json`)."""

    reviews_file: Path

    def _require_initialized(self) -> None: ...
    def _encryption_key(self) -> bytes | None: ...

    def _read_reviews_store_raw(self) -> dict[str, Any]:
        if not self.reviews_file.is_file():
            return {"schema_version": REVIEWS_SCHEMA_VERSION, "pairs": {}}
        raw = self.reviews_file.read_bytes()
        key = self._encryption_key()
        if key or is_sealed_bytes(raw):
            if not key:
                raise VcsError("Repository vault locked", error_code="VCS_VAULT_LOCKED")
            try:
                raw = open_bytes(key, raw, aad=_REVIEWS_VAULT_AAD)
            except VaultDecryptionError as exc:
                raise VcsError("Repository vault locked", error_code="VCS_VAULT_LOCKED") from exc
        payload = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(payload, dict):
            return {"schema_version": REVIEWS_SCHEMA_VERSION, "pairs": {}}
        pairs = payload.get("pairs")
        if not isinstance(pairs, dict):
            pairs = {}
        return {
            "schema_version": str(payload.get("schema_version") or REVIEWS_SCHEMA_VERSION),
            "pairs": pairs,
        }

    def _write_reviews_store_raw(self, store_payload: dict[str, Any]) -> None:
        out_payload = {
            "schema_version": REVIEWS_SCHEMA_VERSION,
            "pairs": store_payload.get("pairs", {}),
        }
        key = self._encryption_key()
        if key:
            text = json.dumps(out_payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            sealed = seal_bytes(key, text.encode("utf-8"), aad=_REVIEWS_VAULT_AAD)
            _atomic_write_bytes(self.reviews_file, sealed)
        else:
            _atomic_write_json(self.reviews_file, out_payload)

    def get_review(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
    ) -> dict[str, Any]:
        """Return the review record for `(base_canonical_sha256, head_canonical_sha256)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        store = self._read_reviews_store_raw()
        raw_rec = store["pairs"].get(pair_key)
        if not isinstance(raw_rec, Mapping):
            return _empty_review_record(base_sha, head_sha)
        return _ensure_record_shape(raw_rec, base_sha, head_sha)

    def upsert_review_pin(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        *,
        x_mm: float,
        y_mm: float,
        body: str,
        author: str = "reviewer",
        pin_id: str | None = None,
        ecn_id: str | None = None,
        refdes: str | None = None,
        layer: str | None = None,
        status: str = "open",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create or update a spatial review pin. Returns `(pin, review_record)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        try:
            fx = float(x_mm)
            fy = float(y_mm)
        except (TypeError, ValueError) as exc:
            raise VcsError(
                "Pin coordinates must be finite numbers.",
                error_code="VCS_INVALID_PIN",
            ) from exc
        if not (math.isfinite(fx) and math.isfinite(fy)):
            raise VcsError("Pin coordinates must be finite numbers.", error_code="VCS_INVALID_PIN")
        clean_body = str(body or "").strip()
        if not clean_body:
            raise VcsError("Pin comment body must be non-empty.", error_code="VCS_INVALID_PIN")
        clean_status = str(status or "open").strip().lower()
        if clean_status not in _VALID_PIN_STATUSES:
            raise VcsError(
                f"Invalid pin status {status!r}; expected 'open' or 'resolved'.",
                error_code="VCS_INVALID_PIN",
            )
        clean_author = _clean_author(author)
        clean_pin_id = _clean_opt_str(pin_id) or f"pin_{uuid.uuid4().hex[:16]}"
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            existing = next((p for p in rec["pins"] if p["pin_id"] == clean_pin_id), None)
            if existing is not None:
                existing["x_mm"] = round(fx, 4)
                existing["y_mm"] = round(fy, 4)
                existing["body"] = clean_body
                existing["status"] = clean_status
                if ecn_id is not None:
                    existing["ecn_id"] = _clean_opt_str(ecn_id)
                if refdes is not None:
                    existing["refdes"] = _clean_opt_str(refdes)
                if layer is not None:
                    existing["layer"] = _clean_opt_str(layer)
                existing["updated_at_utc"] = now_iso
                target_pin = existing
            else:
                target_pin = {
                    "pin_id": clean_pin_id,
                    "x_mm": round(fx, 4),
                    "y_mm": round(fy, 4),
                    "ecn_id": _clean_opt_str(ecn_id),
                    "refdes": _clean_opt_str(refdes),
                    "layer": _clean_opt_str(layer),
                    "status": clean_status,
                    "author": clean_author,
                    "body": clean_body,
                    "created_at_utc": now_iso,
                    "updated_at_utc": now_iso,
                    "replies": [],
                }
                rec["pins"].append(target_pin)
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(target_pin), copy.deepcopy(rec)

    def reply_review_pin(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        pin_id: str,
        *,
        body: str,
        author: str = "reviewer",
        reply_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Append a threaded reply to an existing spatial pin. Returns `(reply, review_record)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_pin_id = _clean_opt_str(pin_id)
        if not clean_pin_id:
            raise VcsError("pin_id is required.", error_code="VCS_INVALID_PIN")
        clean_body = str(body or "").strip()
        if not clean_body:
            raise VcsError("Reply body must be non-empty.", error_code="VCS_INVALID_PIN")
        clean_reply_id = _clean_opt_str(reply_id) or f"rep_{uuid.uuid4().hex[:16]}"
        clean_author = _clean_author(author)
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            target_pin = next((p for p in rec["pins"] if p["pin_id"] == clean_pin_id), None)
            if target_pin is None:
                raise VcsError(
                    f"Review pin not found: {clean_pin_id!r}",
                    error_code="VCS_REVIEW_PIN_NOT_FOUND",
                )
            existing_rep = next(
                (r for r in target_pin["replies"] if r["reply_id"] == clean_reply_id), None
            )
            if existing_rep is not None:
                return copy.deepcopy(existing_rep), copy.deepcopy(rec)
            reply = {
                "reply_id": clean_reply_id,
                "author": clean_author,
                "body": clean_body,
                "created_at_utc": now_iso,
            }
            target_pin["replies"].append(reply)
            target_pin["updated_at_utc"] = now_iso
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(reply), copy.deepcopy(rec)

    def set_review_pin_status(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        pin_id: str,
        *,
        status: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Update a pin's status (`open` or `resolved`). Returns `(pin, review_record)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_pin_id = _clean_opt_str(pin_id)
        if not clean_pin_id:
            raise VcsError("pin_id is required.", error_code="VCS_INVALID_PIN")
        clean_status = str(status or "").strip().lower()
        if clean_status not in _VALID_PIN_STATUSES:
            raise VcsError(
                f"Invalid pin status {status!r}; expected 'open' or 'resolved'.",
                error_code="VCS_INVALID_PIN",
            )
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            target_pin = next((p for p in rec["pins"] if p["pin_id"] == clean_pin_id), None)
            if target_pin is None:
                raise VcsError(
                    f"Review pin not found: {clean_pin_id!r}",
                    error_code="VCS_REVIEW_PIN_NOT_FOUND",
                )
            target_pin["status"] = clean_status
            target_pin["updated_at_utc"] = now_iso
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(target_pin), copy.deepcopy(rec)

    def delete_review_pin(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        pin_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Delete a spatial review pin by pin_id. Returns `(deleted_pin, review_record)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_pin_id = _clean_opt_str(pin_id)
        if not clean_pin_id:
            raise VcsError("pin_id is required.", error_code="VCS_INVALID_PIN")
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            target_idx = next(
                (i for i, p in enumerate(rec["pins"]) if p["pin_id"] == clean_pin_id),
                None,
            )
            if target_idx is None:
                raise VcsError(
                    f"Review pin not found: {clean_pin_id!r}",
                    error_code="VCS_REVIEW_PIN_NOT_FOUND",
                )
            deleted_pin = rec["pins"].pop(target_idx)
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(deleted_pin), copy.deepcopy(rec)

    def set_ecn_review_status(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        ecn_id: str,
        *,
        status: str,
        author: str = "reviewer",
        note: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Set per-ECN status (`pending`, `approved`, or `needs_fix`)."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_ecn_id = _clean_opt_str(ecn_id)
        if not clean_ecn_id:
            raise VcsError("ecn_id is required.", error_code="VCS_INVALID_ECN_STATUS")
        clean_status = str(status or "").strip().lower()
        if clean_status not in _VALID_ECN_STATUSES:
            raise VcsError(
                f"Invalid ECN status {status!r}; expected 'pending', 'approved', or 'needs_fix'.",
                error_code="VCS_INVALID_ECN_STATUS",
            )
        now_iso = _utc_iso()
        entry = {
            "status": clean_status,
            "author": _clean_author(author),
            "note": str(note or "").strip(),
            "updated_at_utc": now_iso,
        }

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            rec["ecn_statuses"][clean_ecn_id] = entry
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(entry), copy.deepcopy(rec)

    def update_review_checklist(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        items: Sequence[Mapping[str, Any]],
        *,
        author: str = "reviewer",
    ) -> dict[str, Any]:
        """Update one or more checklist items for a revision pair."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            raise VcsError(
                "items must be a list of checklist objects.",
                error_code="VCS_INVALID_CHECKLIST",
            )
        clean_author = _clean_author(author)
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            by_id = {item["item_id"]: item for item in rec["checklist"]}
            for raw_item in items:
                if not isinstance(raw_item, Mapping):
                    continue
                item_id = _clean_opt_str(raw_item.get("item_id"))
                if not item_id:
                    continue
                checked = bool(raw_item.get("checked", False))
                item_author = _clean_author(raw_item.get("author") or clean_author)
                if item_id in by_id:
                    by_id[item_id]["checked"] = checked
                    if raw_item.get("label"):
                        by_id[item_id]["label"] = str(raw_item["label"]).strip()
                    by_id[item_id]["author"] = item_author
                    by_id[item_id]["updated_at_utc"] = now_iso
                else:
                    new_item = {
                        "item_id": item_id,
                        "label": str(raw_item.get("label") or item_id).strip(),
                        "checked": checked,
                        "author": item_author,
                        "updated_at_utc": now_iso,
                    }
                    rec["checklist"].append(new_item)
                    by_id[item_id] = new_item
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(rec)

    def delete_review_checklist_item(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        item_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Delete a checklist item by item_id. Returns `(deleted_item, review_record)`."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_item_id = _clean_opt_str(item_id)
        if not clean_item_id:
            raise VcsError("item_id is required.", error_code="VCS_INVALID_CHECKLIST")
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            target_idx = next(
                (i for i, item in enumerate(rec["checklist"]) if item["item_id"] == clean_item_id),
                None,
            )
            if target_idx is None:
                raise VcsError(
                    f"Review checklist item not found: {clean_item_id!r}",
                    error_code="VCS_REVIEW_CHECKLIST_NOT_FOUND",
                )
            deleted_item = rec["checklist"].pop(target_idx)
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(deleted_item), copy.deepcopy(rec)

    def record_review_signoff(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        *,
        decision: str,
        author: str,
        note: str = "",
        signoff_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Record an Approve or Request Changes signoff entry for the revision pair."""
        self._require_initialized()
        base_sha, head_sha, pair_key = _review_pair_key(
            base_canonical_sha256, head_canonical_sha256
        )
        clean_decision = str(decision or "").strip().lower()
        if clean_decision not in _VALID_SIGNOFF_DECISIONS:
            raise VcsError(
                f"Invalid signoff decision {decision!r}; expected 'approve' or 'request_changes'.",
                error_code="VCS_INVALID_SIGNOFF",
            )
        clean_author = str(author or "").strip()
        if not clean_author:
            raise VcsError("Signoff author must be non-empty.", error_code="VCS_INVALID_SIGNOFF")
        clean_signoff_id = _clean_opt_str(signoff_id) or f"sig_{uuid.uuid4().hex[:16]}"
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)
            existing = next(
                (s for s in rec["signoffs"] if s["signoff_id"] == clean_signoff_id), None
            )
            if existing is not None:
                return copy.deepcopy(existing), copy.deepcopy(rec)
            unresolved_pins = sum(1 for p in rec["pins"] if p.get("status") != "resolved")
            cl_total = len(rec["checklist"])
            cl_done = sum(1 for item in rec["checklist"] if item.get("checked"))
            entry = {
                "signoff_id": clean_signoff_id,
                "decision": clean_decision,
                "author": clean_author,
                "note": str(note or "").strip(),
                "unresolved_pins_count": unresolved_pins,
                "checklist_completed": cl_done,
                "checklist_total": cl_total,
                "created_at_utc": now_iso,
            }
            rec["signoffs"].append(entry)
            rec["updated_at_utc"] = now_iso
            store["pairs"][pair_key] = rec
            self._write_reviews_store_raw(store)
            return copy.deepcopy(entry), copy.deepcopy(rec)

    def export_review_bundle(
        self,
        base_canonical_sha256: str,
        head_canonical_sha256: str,
        *,
        base_label: str = "",
        head_label: str = "",
    ) -> dict[str, Any]:
        """Build a portable JSON review bundle for offline round-trip."""
        rec = self.get_review(base_canonical_sha256, head_canonical_sha256)
        return {
            "schema_version": REVIEW_BUNDLE_SCHEMA_VERSION,
            "base_canonical_sha256": rec["base_canonical_sha256"],
            "head_canonical_sha256": rec["head_canonical_sha256"],
            "base_label": str(base_label or ""),
            "head_label": str(head_label or ""),
            "exported_at_utc": _utc_iso(),
            "pins": rec["pins"],
            "ecn_statuses": rec["ecn_statuses"],
            "checklist": rec["checklist"],
            "signoffs": rec["signoffs"],
        }

    def import_review_bundle(
        self,
        bundle: Mapping[str, Any],
        *,
        base_canonical_sha256: str | None = None,
        head_canonical_sha256: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        """Deterministically merge an exported review bundle into `.eprjphys/reviews.json`.

        Matches `pin_id`, `reply_id`, and `signoff_id` so repeated imports never duplicate
        comments or overwrite newer status updates. Returns `(merged_review, stats)`.
        """
        self._require_initialized()
        if not isinstance(bundle, Mapping):
            raise VcsError("Review bundle must be a JSON object.", error_code="VCS_INVALID_BUNDLE")

        bundle_base = _clean_opt_str(bundle.get("base_canonical_sha256"))
        bundle_head = _clean_opt_str(bundle.get("head_canonical_sha256"))
        eff_base = base_canonical_sha256 or bundle_base
        eff_head = head_canonical_sha256 or bundle_head
        if not eff_base or not eff_head:
            raise VcsError(
                "Review bundle must include base_canonical_sha256 and head_canonical_sha256.",
                error_code="VCS_INVALID_BUNDLE",
            )
        base_sha, head_sha, pair_key = _review_pair_key(eff_base, eff_head)
        if bundle_base and bundle_base.lower() != base_sha:
            raise VcsError(
                "Review bundle base_canonical_sha256 does not match the active diff pair.",
                error_code="VCS_REVIEW_PAIR_MISMATCH",
            )
        if bundle_head and bundle_head.lower() != head_sha:
            raise VcsError(
                "Review bundle head_canonical_sha256 does not match the active diff pair.",
                error_code="VCS_REVIEW_PAIR_MISMATCH",
            )

        stats: dict[str, int] = {
            "added_pins": 0,
            "updated_pins": 0,
            "added_replies": 0,
            "updated_ecn_statuses": 0,
            "updated_checklist": 0,
            "added_signoffs": 0,
        }
        now_iso = _utc_iso()

        with sidecar_write_lock(self.reviews_file):
            store = self._read_reviews_store_raw()
            rec = _ensure_record_shape(store["pairs"].get(pair_key) or {}, base_sha, head_sha)

            # 1. Merge pins & replies deterministically by pin_id and reply_id
            pins_by_id = {p["pin_id"]: p for p in rec["pins"]}
            incoming_pins = bundle.get("pins")
            if isinstance(incoming_pins, list):
                for raw_pin in incoming_pins:
                    if not isinstance(raw_pin, Mapping):
                        continue
                    inc = _normalize_pin(raw_pin)
                    if inc is None:
                        continue
                    existing = pins_by_id.get(inc["pin_id"])
                    if existing is None:
                        rec["pins"].append(inc)
                        pins_by_id[inc["pin_id"]] = inc
                        stats["added_pins"] += 1
                        continue
                    # Merge replies without duplicates
                    existing_reply_ids = {r["reply_id"] for r in existing["replies"]}
                    replies_changed = False
                    for rep in inc["replies"]:
                        if rep["reply_id"] not in existing_reply_ids:
                            existing["replies"].append(rep)
                            existing_reply_ids.add(rep["reply_id"])
                            stats["added_replies"] += 1
                            replies_changed = True
                    if replies_changed:
                        existing["replies"].sort(key=lambda r: (r["created_at_utc"], r["reply_id"]))
                    # Update mutable pin fields only if incoming updated_at_utc is strictly newer
                    if _parse_ts_safe(inc["updated_at_utc"]) > _parse_ts_safe(
                        existing.get("updated_at_utc")
                    ):
                        existing["status"] = inc["status"]
                        if inc["body"]:
                            existing["body"] = inc["body"]
                        existing["x_mm"] = inc["x_mm"]
                        existing["y_mm"] = inc["y_mm"]
                        if inc["ecn_id"] is not None:
                            existing["ecn_id"] = inc["ecn_id"]
                        if inc["refdes"] is not None:
                            existing["refdes"] = inc["refdes"]
                        if inc["layer"] is not None:
                            existing["layer"] = inc["layer"]
                        existing["updated_at_utc"] = inc["updated_at_utc"]
                        stats["updated_pins"] += 1

            # 2. Merge per-ECN statuses (newer updated_at_utc wins)
            incoming_ecns = bundle.get("ecn_statuses")
            if isinstance(incoming_ecns, Mapping):
                for eid, raw_entry in incoming_ecns.items():
                    clean_eid = _clean_opt_str(eid)
                    if not clean_eid or not isinstance(raw_entry, Mapping):
                        continue
                    inc_entry = _normalize_ecn_status(raw_entry)
                    if inc_entry is None:
                        continue
                    existing_entry = rec["ecn_statuses"].get(clean_eid)
                    if existing_entry is None or _parse_ts_safe(
                        inc_entry["updated_at_utc"]
                    ) > _parse_ts_safe(existing_entry.get("updated_at_utc")):
                        rec["ecn_statuses"][clean_eid] = inc_entry
                        stats["updated_ecn_statuses"] += 1

            # 3. Merge checklist items (newer updated_at_utc wins)
            cl_by_id = {item["item_id"]: item for item in rec["checklist"]}
            incoming_cl = bundle.get("checklist")
            if isinstance(incoming_cl, list):
                for raw_item in incoming_cl:
                    if not isinstance(raw_item, Mapping):
                        continue
                    inc_item = _normalize_checklist_item(raw_item)
                    if inc_item is None:
                        continue
                    existing_item = cl_by_id.get(inc_item["item_id"])
                    if existing_item is None:
                        rec["checklist"].append(inc_item)
                        cl_by_id[inc_item["item_id"]] = inc_item
                        stats["updated_checklist"] += 1
                    elif _parse_ts_safe(inc_item["updated_at_utc"]) > _parse_ts_safe(
                        existing_item.get("updated_at_utc")
                    ):
                        existing_item["checked"] = inc_item["checked"]
                        existing_item["label"] = inc_item["label"]
                        existing_item["author"] = inc_item["author"]
                        existing_item["updated_at_utc"] = inc_item["updated_at_utc"]
                        stats["updated_checklist"] += 1

            # 4. Merge signoffs deterministically by signoff_id
            existing_sig_ids = {s["signoff_id"] for s in rec["signoffs"]}
            incoming_sigs = bundle.get("signoffs")
            if isinstance(incoming_sigs, list):
                sigs_changed = False
                for raw_sig in incoming_sigs:
                    if not isinstance(raw_sig, Mapping):
                        continue
                    inc_sig = _normalize_signoff(raw_sig)
                    if inc_sig is None or inc_sig["signoff_id"] in existing_sig_ids:
                        continue
                    rec["signoffs"].append(inc_sig)
                    existing_sig_ids.add(inc_sig["signoff_id"])
                    stats["added_signoffs"] += 1
                    sigs_changed = True
                if sigs_changed:
                    rec["signoffs"].sort(key=lambda s: (s["created_at_utc"], s["signoff_id"]))

            if any(stats.values()):
                rec["updated_at_utc"] = now_iso
                store["pairs"][pair_key] = rec
                self._write_reviews_store_raw(store)
            return copy.deepcopy(rec), stats


__all__ = [
    "DEFAULT_REVIEW_CHECKLIST",
    "_HardwareRepoReviewsMixin",
]
