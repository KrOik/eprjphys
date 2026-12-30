"""Read-only inputs of a CI run: source digests, BOM rows, design.json and power intent."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.vcs.manifest import ConstraintsConfig, ProjectManifest


def _compute_file_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def compute_path_sha256(target: Path) -> str:
    """Compute a strictly read-only deterministic SHA-256 for a file or directory."""
    if target.is_file():
        return _compute_file_sha256(target)
    if target.is_dir():
        tree_hasher = hashlib.sha256()
        for child in sorted(
            (p for p in target.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(target).as_posix(),
        ):
            rel = child.relative_to(target).as_posix()
            size = child.stat().st_size
            file_hash = _compute_file_sha256(child)
            tree_hasher.update(f"{rel}\0{size}\0{file_hash}\n".encode())
        return tree_hasher.hexdigest()
    raise FileNotFoundError(f"Board path not found: {target}")


_compute_path_sha256 = compute_path_sha256


def _bom_rows_from_board(board: BoardGeometry) -> list[dict[str, Any]]:
    return [
        {
            "refdes": c.refdes,
            "value": c.value,
            "footprint": c.footprint,
            "part_class": c.part_class,
            "layer": c.layer,
            "x_mm": c.x_mm,
            "y_mm": c.y_mm,
            "dnp": bool(c.dnp),
        }
        for c in board.components
    ]


def _extract_bom(board_path: Path, board: BoardGeometry) -> list[dict[str, Any]]:
    try:
        from eprjphys.vcs.archive import extract_board_bom

        return extract_board_bom(board_path, board)
    except Exception:
        return _bom_rows_from_board(board)


def _resolve_design_json(
    constraints: ConstraintsConfig,
    *,
    manifest_path: Path | None,
    board_path: Path,
) -> dict[str, Any] | None:
    """Load optional ``design.json`` referenced by ``constraints.design_json``."""
    raw_ref = getattr(constraints, "design_json", None)
    if not raw_ref:
        return None
    candidates: list[Path] = []
    ref_p = Path(str(raw_ref))
    if ref_p.is_absolute():
        candidates.append(ref_p)
    else:
        if manifest_path is not None:
            candidates.append(manifest_path.parent / ref_p)
        base_dir = board_path if board_path.is_dir() else board_path.parent
        candidates.append(base_dir / ref_p)
    for cand in candidates:
        if cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, json.JSONDecodeError):
                return None
    return None


def _is_jlc_container_path(board_path: Path) -> bool:
    """Return True for JLC ``.eprj3`` directories/index files or ``.epro2`` archives."""
    if board_path.is_dir():
        return True
    return board_path.suffix.lower() in {".eprj3", ".epro2"}


def _resolve_intent_path(
    manifest: ProjectManifest,
    *,
    manifest_path: Path | None,
    board_path: Path,
) -> Path | None:
    if not manifest.project.intent:
        return None
    raw = Path(manifest.project.intent)
    if raw.is_absolute():
        return raw if raw.is_file() else None
    if manifest_path is not None:
        candidate = manifest_path.parent / raw
        if candidate.is_file():
            return candidate
    candidate = board_path.parent / raw
    return candidate if candidate.is_file() else None


resolve_design_json = _resolve_design_json
