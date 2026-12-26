"""Read-only native cross-check. Only temporary project copies are ever saved."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import shapely as sh

from eprjphys.formats import kicad_geometry as k
from eprjphys.solvers.assembly_check import read_root


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fill_digest(root):
    """Ignore polygon start vertex, winding and tessellation order, not copper changes."""
    names = {v[0]: v[1] for n in k._children(root, "net") if len(v := k._atoms(n)) > 1}
    fills = defaultdict(list)
    for zone in k._children(root, "zone"):
        if k._child(zone, "keepout"):
            continue
        net = k._child_str(zone, "net_name") or k._net_name(k._child(zone, "net"), names)
        for fill in k._children(zone, "filled_polygon"):
            layer = k._child_str(fill, "layer") or k._child_str(zone, "layer")
            ring = k._pts_ring(fill)
            if not layer or len(ring) < 3:
                raise ValueError("incomplete saved zone geometry")
            # KiCad encodes holes as a slit to the exterior. Remove zero-width
            # bridges before canonicalizing actual planar copper.
            g = sh.Polygon(ring)
            if not g.is_valid:
                g = g.buffer(0)
            if g.is_empty:
                raise ValueError("empty saved copper polygon")
            fills[layer, net].append(g)
    digest = hashlib.sha256()
    for key, polygons in sorted(fills.items()):
        digest.update(json.dumps(key).encode())
        geometry = sh.union_all(polygons, grid_size=1e-6)
        digest.update(sh.to_wkb(sh.normalize(geometry), byte_order=1))
    return digest.hexdigest()


def _run(pcb, output, *, save):
    flags = ["--refill-zones", "--severity-all", "--format", "json", "-o", output.name]
    if save:
        flags.append("--save-board")
    # No shell or project-local executable search. The KiCad process must
    # not inherit a bundled Python runtime intended only for the solver.
    exe = shutil.which("kicad-cli")
    if not exe:
        raise FileNotFoundError("kicad-cli not found on PATH")
    env = {name: v for name, v in os.environ.items() if name not in {"PYTHONPATH", "PYTHONHOME"}}
    run_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = subprocess.run(
        [str(Path(exe).resolve()), "pcb", "drc", *flags, pcb.name],
        cwd=pcb.parent,
        capture_output=True,
        env=env,
        timeout=300,
        check=False,
        **run_kwargs,
    )
    if proc.returncode or not output.is_file():
        diagnostic = (proc.stderr or proc.stdout).decode("utf-8", errors="replace")[-600:]
        raise RuntimeError(f"native DRC failed ({proc.returncode}): {diagnostic}")
    return json.loads(output.read_bytes())


def _read_report(data, pcb, strict):
    if (
        Path(data.get("source", "")).name != pcb.name
        or not data.get("kicad_version")
        or not {"error", "warning"}.issubset(data.get("included_severities", ()))
        or not all(
            isinstance(data.get(k), list)
            for k in ("unconnected_items", "violations", "ignored_checks")
        )
    ):
        raise ValueError("incomplete native DRC report or wrong source")
    ignored = [r["key"] for r in data["ignored_checks"]]
    if strict and "courtyards_overlap" in ignored:
        raise ValueError("native courtyard check still disabled")
    counts = Counter()
    for row in data["violations"]:
        if not row.get("type") or row.get("severity") not in {"error", "warning", "exclusion"}:
            raise ValueError("unknown native violation or severity")
        counts[row["severity"]] += 1
        if strict and row["type"] == "courtyards_overlap" and row["severity"] != "error":
            raise ValueError("native overlap was excluded or downgraded")
    return dict(
        source=pcb.name,
        version=data["kicad_version"],
        errors=counts["error"],
        warnings=counts["warning"],
        excluded=counts["exclusion"],
        unconnected=len(data["unconnected_items"]),
        ignored=ignored,
        violations=data["violations"],
        unconnected_items=data["unconnected_items"],
    )


def _footprint_meta(root):
    by_uuid = {}
    for fp in (*k._children(root, "footprint"), *k._children(root, "module")):
        ref = k._footprint_text(fp, "reference")
        lock = k._child(fp, "locked")
        locked = "locked" in k._atoms(fp) or (
            lock is not None and k._child_str(fp, "locked") not in ("no", "0")
        )
        pad_types = {
            atoms[1] for pad in k._children(fp, "pad") if len(atoms := k._atoms(pad)) >= 2
        }
        meta = dict(
            ref=ref or None,
            locked=bool(locked),
            mixed_smd_pth=("smd" in pad_types and "thru_hole" in pad_types),
        )
        uid = k._child_str(fp, "uuid") or k._child_str(fp, "tstamp")
        if uid:
            by_uuid[uid] = dict(meta, uuid=uid)
        for pad in k._children(fp, "pad"):
            puid = k._child_str(pad, "uuid") or k._child_str(pad, "tstamp")
            if puid:
                by_uuid[puid] = dict(meta, uuid=puid)
    return by_uuid


def _attribute_errors(reports, meta_by_uuid):
    out = {}
    for mode in ("original", "strict"):
        entries = []
        for row in reports[mode]["violations"]:
            if row["severity"] != "error":
                continue
            items = []
            for item in row.get("items", []):
                uid = item.get("uuid") if isinstance(item, dict) else None
                info = meta_by_uuid.get(uid) if uid else None
                items.append(
                    dict(
                        uuid=uid,
                        ref=info["ref"] if info else None,
                        locked=info["locked"] if info else False,
                        mixed_smd_pth=info["mixed_smd_pth"] if info else False,
                    )
                )
            entries.append(
                dict(
                    type=row["type"],
                    severity=row["severity"],
                    items=items,
                    all_locked_mixed_smd_pth=bool(items)
                    and all(i["ref"] and i["locked"] and i["mixed_smd_pth"] for i in items),
                )
            )
        out[mode] = entries
    return out


def native_check(path: Path, root, assembly):
    project = path.with_suffix(".kicad_pro")
    if not project.is_file() or project.is_symlink():
        raise ValueError("a matching local KiCad project is required for native signoff")
    saved = _fill_digest(root)
    original_settings = json.loads(project.read_bytes())
    rules = original_settings.setdefault("board", {}).setdefault("design_settings", {})
    severities = rules.setdefault("rule_severities", {})
    previous = severities.get("courtyards_overlap", "default")
    severities["courtyards_overlap"] = "error"
    reports = {}
    with tempfile.TemporaryDirectory(prefix="eprjphys-drc-") as temp:
        for mode in ("original", "strict"):
            folder = Path(temp) / mode
            folder.mkdir()
            pcb = folder / path.name
            for src in (
                path,
                project,
                path.with_suffix(".kicad_dru"),
                path.parent / "fp-lib-table",
            ):
                if src.is_symlink():
                    raise ValueError("refusing a symlinked project input")
                if src.is_file():
                    shutil.copyfile(src, folder / src.name)
            strict = mode == "strict"
            if strict:
                (folder / project.name).write_text(json.dumps(original_settings), encoding="utf8")
            raw = _run(pcb, folder / "drc.json", save=not strict)
            reports[mode] = _read_report(raw, pcb, strict)
            if not strict:
                refilled = _fill_digest(read_root(pcb))
    refs = {
        k._child_str(fp, "uuid") or k._child_str(fp, "tstamp"): k._footprint_text(fp, "reference")
        for fp in (*k._children(root, "footprint"), *k._children(root, "module"))
    }
    native_pairs = []
    for row in reports["strict"]["violations"]:
        if row["type"] == "courtyards_overlap":
            pair = [refs.get(item.get("uuid")) for item in row.get("items", [])]
            if len(pair) != 2 or not all(pair):
                raise ValueError("could not attribute native courtyard overlap")
            native_pairs.append(sorted(pair))
    calculated = [
        sorted(r["refs"])
        for r in assembly["findings"]
        if r["kind"] == "courtyard" and r["relation"] == "overlap"
    ]
    differences = sorted(set(map(tuple, calculated)) ^ set(map(tuple, native_pairs)))
    blocked = any(r["errors"] or r["unconnected"] for r in reports.values())
    warnings = any(r["warnings"] or r["excluded"] for r in reports.values())
    error_attribution = _attribute_errors(reports, _footprint_meta(root))
    return dict(
        **reports,
        status="blocked"
        if blocked
        else "unchecked"
        if saved != refilled
        else "review"
        if differences or warnings
        else "pass",
        previous_courtyards_overlap=previous,
        strict_courtyards_overlap="error",
        native_pairs=sorted(native_pairs),
        disagreement=differences,
        error_attribution=error_attribution,
        saved_fill_sha256=saved,
        refilled_sha256=refilled,
        fill_matches=saved == refilled,
    )
