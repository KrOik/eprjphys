"""Saved-board drawing aids shared by CLI and MCP. Only layout_copy creates a file."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from eprjphys.core.ir import BoardGeometry
from eprjphys.orchestration.project_cache import Project, read_project


def _result(project: Project, schema: str, evidence: dict) -> dict:
    from eprjphys.vcs.archive import compute_file_sha256

    result = {
        "schema": schema,
        "board_revision": project.handle_revision,
        "source_sha256": compute_file_sha256(project.path) if project.path.is_file() else None,
        **project.scope,
        **evidence,
    }
    project.confirm_current()
    return result


def read_placement_metadata(
    path: Path | str, board: BoardGeometry, *, pcb_index: int | None = None
) -> dict:
    """Read lock evidence from the selected saved document. Never merge PCB record IDs."""
    from eprjphys.adapters.jlc_eprj3 import BoardSource as _BoardSource
    from eprjphys.adapters.jlc_eprj3 import resolve_jlc_source as _resolve_jlc_source
    from eprjphys.adapters.jlc_footprints import jlc_to_mm as _mm
    from eprjphys.adapters.pcb_documents import pcb_documents

    path = Path(path)
    docs = pcb_documents(path)
    if pcb_index is None and len(docs) == 1:
        pcb_index = 1
    if type(pcb_index) is not int or not 1 <= pcb_index <= len(docs):
        raise ValueError("Select a valid 1-based pcb_index for placement metadata.")
    doc = docs[pcb_index - 1]
    result = {}
    if doc.kicad:
        from eprjphys.solvers.assembly_check import check_assembly, read_root

        pcb = path / doc.member if doc.member else path
        check_assembly(read_root(pcb.with_suffix(".kicad_pcb")), board, placement=result)
        return result

    target, archive = _resolve_jlc_source(path)
    source = _BoardSource(target, doc.member, doc.ordinal)
    if target.is_dir():
        source.read_folder()
    elif archive:
        source.read_archive()
    else:
        source.read_file()
    parts = {p.component_id: p for p in board.components}
    for rid, record, _ in source.state.records["COMPONENT"].take():
        part = parts.get(rid)
        if part is None or "x" not in record or "y" not in record:
            continue
        anchor = (_mm(record["x"]), _mm(record["y"]))
        angle = float(record.get("angle") or 0)
        if anchor != (part.x_mm, part.y_mm) or angle != part.angle_deg:
            raise ValueError("Placement metadata differs from the selected board. Reload it.")
        flags = [record[k] for k in ("locked", "primitiveLock", "lock") if k in record]
        locked = None
        if any(f is True or f == 1 for f in flags):
            locked = True
        elif flags and all(f is False or f == 0 for f in flags):
            locked = False
        result[part.refdes] = dict(anchor=anchor, angle=angle, locked=locked)
    return result


def placement_options(project: Project, **options) -> dict:
    from eprjphys.solvers.placement_options import (
        analyze_placement_options,
    )

    project.require_single()
    placement = read_placement_metadata(project.path, project.board, **project.scope)
    evidence = analyze_placement_options(project.board, placement=placement, **options)
    return _result(project, "eprjphys.placement-options.v1", evidence)


def _circuit(board):
    return (
        sorted((c.refdes, c.footprint, c.value, c.dnp) for c in board.components),
        sorted((p.refdes, p.pin, p.net) for p in board.pads),
        board.stackup,
        board.design_rules,
        board.net_classes,
        board.outline,
        board.keepouts,
    )


def _copper_summary(board, *, placed_only=False):
    from eprjphys.solvers.copper_dfm import run_copper_dfm

    # Explicit routed mode: deleting all copper must not make the open-net check disappear.
    dfm = run_copper_dfm(board, placed_only=placed_only)
    errors = [row for row in dfm["findings"] if row["severity"] == "error"]
    return {
        "errors_by_code": dict(sorted(Counter(row["code"] for row in errors).items())),
        "open_groups": {
            row["nets"][0]: int(row["metrics"]["measured_value"])
            for row in errors
            if row["code"] == "D004"
        },
        "skipped": dfm["skipped"],
        "rules": dfm["summary"]["rules"],
    }


def _copy_review(before, after):
    if _circuit(before) != _circuit(after):
        raise ValueError("Layout copy changed the component list, nets or board constraints.")
    # Do not hide lost connections by switching modes between before and after.
    placed = not (
        after.traces or after.polygons or after.pours or any(not v.is_tht_pad for v in after.vias)
    )
    a, b = (_copper_summary(board, placed_only=placed) for board in (before, after))
    return {
        "mode": "placed-only" if placed else "routed",
        "before_dfm": a,
        "current_dfm": b,
        "more_disconnected_nets": sorted(
            net for net, n in b["open_groups"].items() if n > a["open_groups"].get(net, 1)
        ),
        "scope": "Local DFM only. Verified covers format and readback only. No native DRC.",
    }


def _unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"Duplicate layout plan key: {key}")
        data[key] = value
    return data


def _load_spec(path):
    path = Path(path)
    if path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("Specify an existing .json file for the layout plan or recipe.")
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)


def _bind_recipe(project, recipe):
    from eprjphys.solvers.connection_patterns import bind_pattern

    if isinstance(recipe, dict) and recipe.get("kind") == "repeat-placement":
        from eprjphys.solvers.repeat_placement import repeat_placement

        preview = repeat_placement(
            project.board,
            recipe,
            placement=read_placement_metadata(project.path, project.board, **project.scope),
        )
        return dict(mode="bind", kind=recipe["kind"], preview=preview)
    return bind_pattern(project.board, recipe)


def patterns(project, *, recipe_path=None, limit=30, before_board_path=None):
    from eprjphys.solvers.connection_patterns import (
        bind_pattern,
        compare_patterns,
        discover_patterns,
    )

    project.require_single()
    if not 1 <= limit <= 200:
        raise ValueError("limit must be in [1, 200]")
    if recipe_path is None:
        if before_board_path is not None:
            raise ValueError("Specify a recipe to compare the same endpoints.")
        evidence = discover_patterns(project.board, limit=limit)
    else:
        recipe = _load_spec(recipe_path)
        evidence = _bind_recipe(project, recipe)
        if before_board_path is not None:
            if evidence.get("kind") == "repeat-placement":
                raise ValueError("Repeat placement uses two groups in the same saved board.")
            before = read_project(Path(before_board_path))
            before.require_single()
            if _circuit(before.board) != _circuit(project.board):
                raise ValueError("Incompatible circuit, stackup, rules or board boundary.")
            base = bind_pattern(before.board, recipe)
            evidence["comparison"] = dict(
                before_revision=before.handle_revision, **compare_patterns(base, evidence)
            )
            before.confirm_current()
    result = _result(project, "eprjphys.patterns.v1", evidence)
    preview = result.get("preview", {})
    if (
        preview.get("status") == "candidate"
        and project.path.suffix.lower() == ".epro2"
        and len(project.documents) == 1
        and result["source_sha256"]
    ):
        key = "moves" if result.get("kind") == "repeat-placement" else "lines"
        result["recipe"] = recipe
        result["plan"] = {"source_sha256": result["source_sha256"], key: preview[key]}
    return result


def _replay_preview(source, saved):
    """Reproduce the requested action before handing off to the archive writer."""
    from eprjphys.vcs.archive import compute_file_sha256

    recipe = saved.get("recipe")
    key = "moves" if saved.get("kind") == "repeat-placement" else "lines"
    preview = saved.get("preview")
    if (
        not isinstance(recipe, dict)
        or recipe.get("kind") != saved.get("kind")
        or not isinstance(preview, dict)
        or preview.get("status") != "candidate"
        or not isinstance(saved.get("plan"), dict)
    ):
        raise ValueError("Expected a complete candidate from board patterns.")
    project = read_project(Path(source))
    project.require_single()
    digest = compute_file_sha256(project.path)
    if not digest or digest != saved.get("source_sha256"):
        raise ValueError("Source SHA256 mismatch. Re-run board patterns.")
    actual = _bind_recipe(project, recipe).get("preview", {})
    project.confirm_current()
    if actual.get("status") != "candidate" or not actual.get(key):
        raise ValueError("The connection or placement is no longer a candidate.")
    plan = {"source_sha256": digest, key: actual[key]}

    def canonical(data):
        return json.dumps(data, sort_keys=True, allow_nan=False)

    if canonical(plan) != canonical(saved["plan"]) or canonical(preview.get(key)) != canonical(
        actual[key]
    ):
        raise ValueError("The saved plan differs from the recomputed plugin preview.")
    return plan


def layout_copy(source: Path, plan_path: Path, output: Path) -> dict:
    from eprjphys.adapters.jlc_layout_copy import write_layout_copy

    plan = _load_spec(plan_path)
    replay = isinstance(plan, dict) and plan.get("schema") == "eprjphys.patterns.v1"
    if replay:
        plan = _replay_preview(source, plan)
    result = write_layout_copy(source, output, plan, review=_copy_review)
    return {"schema": "eprjphys.layout-copy.v1", "ok": True, "recipe_replayed": replay, **result}


def _compare(before: Project, current: Project, old: dict, new: dict) -> dict:
    a, b = _copper_summary(before.board), _copper_summary(current.board)
    if a.pop("rules") != b.pop("rules"):
        raise ValueError("Different resolved DFM rules. Recheck both boards under the same rules.")
    regressions = [
        net for net, groups in b["open_groups"].items() if groups > a["open_groups"].get(net, 1)
    ]
    increased = [
        code
        for code, count in b["errors_by_code"].items()
        if count > a["errors_by_code"].get(code, 0)
    ]
    return {
        "before_revision": before.handle_revision,
        "before_metrics": old,
        "delta_by_kind": {k: n - old["by_kind"][k] for k, n in new["by_kind"].items()},
        "before_dfm": a,
        "current_dfm": b,
        "more_disconnected_nets": sorted(regressions),
        "increased_error_codes": increased,
        "action": (
            "review_regression"
            if regressions or increased
            else "review_dfm"
            if b["errors_by_code"] or b["skipped"]
            else "verify_physics"
        ),
        "scope": (
            "Current minus earlier. Local DFM counts can hide changed locations. "
            "Check native DRC, connectivity, route budgets and layout-audit before selection."
        ),
    }


def route_style(
    project: Project,
    *,
    before_board_path: str | Path | None = None,
    before_pcb_index: int | None = None,
    limit: int = 50,
    fragment_mm: float = 0.5,
    diagonal_mm: float = 3.0,
) -> dict:
    from eprjphys.solvers.route_style import analyze_route_style

    if before_pcb_index is not None and before_board_path is None:
        raise ValueError("before_pcb_index requires before_board_path")
    if type(limit) is not int or not 0 <= limit <= 1000:
        raise ValueError("limit must be between 0 and 1000")
    project.require_single()
    thresholds = dict(fragment_mm=fragment_mm, diagonal_mm=diagonal_mm)
    result = analyze_route_style(project.board, limit=limit, **thresholds)
    if before_board_path is not None:
        if not str(before_board_path).strip():
            raise ValueError("Expected a saved board for before_board_path")
        before = read_project(Path(before_board_path), before_pcb_index)
        before.require_single("before_pcb_index")
        if _circuit(before.board) != _circuit(project.board):
            raise ValueError("Incompatible component, pad net, stackup, rules or board outline.")
        old = analyze_route_style(before.board, limit=0, **thresholds)
        result["comparison"] = _compare(before, project, old["metrics"], result["metrics"])
        before.confirm_current()
    return _result(project, "eprjphys.route-style.v1", result)
