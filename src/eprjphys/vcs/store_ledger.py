"""Append-only QoR metric ledger and What-If experiment tracker mixin for `HardwareRepo`."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eprjphys.core.envelope import canonical_json
from eprjphys.core.file_lock import sidecar_write_lock
from eprjphys.vcs.store_errors import (
    EXPERIMENTS_SCHEMA_VERSION,
    RefNotFoundError,
    VcsError,
)
from eprjphys.vcs.store_io import (
    _atomic_write_json,
    _iter_jsonl_lines_reverse,
    _utc_iso,
)


class _HardwareRepoLedgerMixin:
    """Streaming QoR ledger (`ledger.jsonl`) and experiment tracking (`experiments.json`)."""

    ledger_file: Path
    experiments_file: Path

    def _require_initialized(self) -> None: ...
    def current_branch(self) -> str | None: ...
    def _try_resolve_head(self) -> str | None: ...
    def resolve_ref(self, ref: str) -> str: ...

    # ------------------------------------------------------------------
    # OpenROAD-style Append-Only QoR Metric Ledger (`ledger.jsonl`)
    # ------------------------------------------------------------------

    def append_ledger(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Append a QoR / CI metric record to `.eprjphys/ledger.jsonl`."""
        self._require_initialized()
        record = dict(entry)
        record.setdefault("timestamp_utc", _utc_iso())
        record.setdefault("branch", self.current_branch())
        record.setdefault("commit_id", self._try_resolve_head())
        record.setdefault("scope", "board")
        record.setdefault("conditions_hash", None)
        line = canonical_json(record) + "\n"
        with self.ledger_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
        return record

    def read_ledger(
        self,
        *,
        branch: str | None = None,
        commit_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Read QoR metric entries from `.eprjphys/ledger.jsonl` with optional filters.

        When ``limit > 0``, streams chunks backwards from EOF and stops as soon as
        ``limit`` matching records are found, avoiding eager full-file JSON parsing on
        large repositories while preserving chronological (oldest-to-newest) order.
        """
        self._require_initialized()
        if not self.ledger_file.is_file():
            return []

        resolved_commit: str | None = None
        if commit_id is not None:
            try:
                resolved_commit = self.resolve_ref(commit_id)
            except RefNotFoundError:
                resolved_commit = commit_id.strip()

        def _parse_matching(line: str) -> dict[str, Any] | None:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                return None
            if not isinstance(item, dict):
                return None
            if branch is not None and item.get("branch") != branch:
                return None
            if resolved_commit is not None and item.get("commit_id") != resolved_commit:
                return None
            item.setdefault("scope", "board")
            item.setdefault("conditions_hash", None)
            return item

        matched: list[dict[str, Any]] = []
        if limit > 0:
            for line in _iter_jsonl_lines_reverse(self.ledger_file):
                item = _parse_matching(line)
                if item is not None:
                    matched.append(item)
                    if len(matched) >= limit:
                        break
            matched.reverse()
            return matched

        with self.ledger_file.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                item = _parse_matching(line)
                if item is not None:
                    matched.append(item)
        return matched

    # ------------------------------------------------------------------
    # DVC-style Lightweight Experiment / What-If Tracker (`experiments.json`)
    # ------------------------------------------------------------------

    def _read_experiments_raw(self) -> list[dict[str, Any]]:
        if not self.experiments_file.is_file():
            return []
        payload = json.loads(self.experiments_file.read_text(encoding="utf-8-sig"))
        items = payload.get("experiments", [])
        return list(items) if isinstance(items, list) else []

    def _write_experiments_raw(self, experiments: list[dict[str, Any]]) -> None:
        _atomic_write_json(
            self.experiments_file,
            {"schema_version": EXPERIMENTS_SCHEMA_VERSION, "experiments": experiments},
        )

    def record_experiment(
        self,
        name: str,
        base_ref: str,
        params: dict[str, Any],
        metrics: dict[str, Any],
        notes: str = "",
    ) -> dict[str, Any]:
        """Record a lightweight What-If / parameter sweep experiment anchored to *base_ref*."""
        self._require_initialized()
        clean_name = name.strip()
        if not clean_name:
            raise VcsError("Experiment name must be non-empty.", error_code="VCS_INVALID_EXP")

        base_commit_id = self.resolve_ref(base_ref)
        record: dict[str, Any] = {
            "exp_id": f"exp_{uuid.uuid4().hex[:12]}",
            "name": clean_name,
            "base_ref": base_ref,
            "base_commit_id": base_commit_id,
            "created_at_utc": _utc_iso(),
            "params": dict(params),
            "metrics": dict(metrics),
            "notes": notes.strip(),
        }
        with sidecar_write_lock(self.experiments_file):
            experiments = self._read_experiments_raw()
            experiments.append(record)
            self._write_experiments_raw(experiments)
        return dict(record)

    def list_experiments(self) -> list[dict[str, Any]]:
        """Return all recorded What-If experiments in creation order."""
        self._require_initialized()
        return [dict(item) for item in self._read_experiments_raw()]

    def compare_experiments(self, exp_ids: Sequence[str]) -> dict[str, Any]:
        """Build a deterministic comparison matrix across experiments (by `exp_id` or `name`)."""
        self._require_initialized()
        if not exp_ids:
            raise VcsError(
                "compare_experiments requires at least one experiment ID.",
                error_code="VCS_INVALID_EXP",
            )

        all_exps = self._read_experiments_raw()
        by_id = {str(e["exp_id"]): e for e in all_exps}
        by_name: dict[str, dict[str, Any]] = {}
        for exp in all_exps:
            by_name[str(exp["name"])] = exp

        selected: list[dict[str, Any]] = []
        for token in exp_ids:
            found = by_id.get(token) or by_name.get(token)
            if found is None:
                raise VcsError(f"Experiment not found: {token!r}", error_code="VCS_EXP_NOT_FOUND")
            selected.append(dict(found))

        param_keys = sorted({k for exp in selected for k in (exp.get("params") or {})})
        metric_keys = sorted({k for exp in selected for k in (exp.get("metrics") or {})})

        baseline = selected[0]
        baseline_metrics = baseline.get("metrics") or {}
        metric_deltas: dict[str, dict[str, float | None]] = {}
        rows: list[dict[str, Any]] = []

        for exp in selected:
            eid = str(exp["exp_id"])
            cur_metrics = exp.get("metrics") or {}
            deltas: dict[str, float | None] = {}
            for key in metric_keys:
                b_val = baseline_metrics.get(key)
                c_val = cur_metrics.get(key)
                if (
                    isinstance(b_val, (int, float))
                    and not isinstance(b_val, bool)
                    and isinstance(c_val, (int, float))
                    and not isinstance(c_val, bool)
                ):
                    deltas[key] = round(float(c_val) - float(b_val), 6)
                else:
                    deltas[key] = None
            metric_deltas[eid] = deltas
            rows.append(
                {
                    "exp_id": eid,
                    "name": exp["name"],
                    "base_commit_id": exp["base_commit_id"],
                    "params": {k: (exp.get("params") or {}).get(k) for k in param_keys},
                    "metrics": {k: cur_metrics.get(k) for k in metric_keys},
                    "deltas": deltas,
                }
            )

        best_by_metric: dict[str, dict[str, dict[str, Any]]] = {}
        for key in metric_keys:
            numeric_pairs = [
                (str(exp["exp_id"]), float((exp.get("metrics") or {})[key]))
                for exp in selected
                if key in (exp.get("metrics") or {})
                and isinstance((exp.get("metrics") or {})[key], (int, float))
                and not isinstance((exp.get("metrics") or {})[key], bool)
            ]
            if numeric_pairs:
                min_pair = min(numeric_pairs, key=lambda pair: pair[1])
                max_pair = max(numeric_pairs, key=lambda pair: pair[1])
                best_by_metric[key] = {
                    "min": {"exp_id": min_pair[0], "value": min_pair[1]},
                    "max": {"exp_id": max_pair[0], "value": max_pair[1]},
                }

        return {
            "baseline_exp_id": str(baseline["exp_id"]),
            "param_keys": param_keys,
            "metric_keys": metric_keys,
            "experiments": selected,
            "metric_deltas": metric_deltas,
            "best_by_metric": best_by_metric,
            "rows": rows,
        }


__all__ = ["_HardwareRepoLedgerMixin"]
