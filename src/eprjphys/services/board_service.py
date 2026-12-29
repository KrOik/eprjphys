"""Transport-agnostic board structure, geometry probe, topology, pinout, and diff services."""

import hashlib
import inspect
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.adapters import load_board
from eprjphys.adapters.lceda_cli import LcedaCliClient, LcedaCliError
from eprjphys.adapters.pcb_documents import load_document
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_MM,
    compact_value,
    dumps_canonical,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
)
from eprjphys.core.query_index import finish_page, search_text, table_page
from eprjphys.core.stackup_presets import list_stackup_presets
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.topology import DEFAULT_DECAP_PROXIMITY_MM
from eprjphys.core.topology_index import select_topology, topology_response
from eprjphys.orchestration.board_studies import file_study
from eprjphys.orchestration.compact_views import compact_probe
from eprjphys.orchestration.project_cache import Project, read_project
from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
from eprjphys.services.output_paths import check_output_root, require_new_output, staged_output
from eprjphys.solvers.board_index import FEATURE_KINDS, VIEWS
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.pad_probes import DEFAULT_GRID_CELLS, MAX_GRID_CELLS, MAX_PAIRS, MAX_PARTS
from eprjphys.solvers.return_path import scan_board_return_paths

PROBE_INDEX_KEYS: frozenset[str] = frozenset(
    {
        "view",
        "columns",
        "pad_names",
        "nets",
        "kinds",
        "layer",
        "search",
        "bbox_mm",
        "tile_mm",
        "include_feature_counts",
        "offset",
    }
)

NEIGHBORHOOD_OPTION_KEYS: frozenset[str] = PROBE_INDEX_KEYS | frozenset(
    {
        "after_board_path",
        "after_pcb_index",
        "refs",
        "moves",
        "pairs",
        "radius_mm",
        "clearance_mm",
        "limit",
        "include_routes",
    }
)

RESISTANCE_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "after_board_path",
        "after_pcb_index",
        "pairs",
        "current_a",
        "sources",
        "sinks",
        "dx_mm",
        "grid_origin_mm",
        "check_dx_mm",
        "port_radius_mm",
        "max_grid_cells",
        "temp_c",
    }
)

PROBE_FIELDS_BY_ACTION: dict[str, frozenset[str]] = {
    "neighborhood": NEIGHBORHOOD_OPTION_KEYS,
    "resistance": RESISTANCE_OPTION_KEYS,
}


def _call_supported(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke `fn` forwarding only keyword arguments supported by its signature."""
    sig = inspect.signature(fn)
    accepts_varkw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_varkw:
        filtered = {k: v for k, v in kwargs.items() if v is not None or k in sig.parameters}
        return fn(*args, **filtered)
    allowed = set(sig.parameters.keys())
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return fn(*args, **filtered)


def validate_output_path(
    raw_path: Any,
    *,
    allowed_suffixes: tuple[str, ...],
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an output file path against path traversal, `.git` writes, and allowed roots."""
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise ValueError("Output path must be a non-empty string.")
    raw_str = str(raw_path)
    candidate = Path(raw_str)
    safe_raw = sanitize_error_text(raw_str)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in output path: {safe_raw!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"Output path {safe_raw!r} must have one of extensions {allowed_suffixes}."
        )
    if any(part.casefold() == ".git" for part in resolved.parts):
        raise ValueError(f"Writing inside .git directory is forbidden: {safe_raw!r}")

    return check_output_root(resolved, allowed_roots)


def compute_board_snapshot_fingerprint(
    board_path: Path,
    *,
    pcb_index: int | None = None,
    refresh: bool = False,
) -> str | None:
    """Compute deterministic layout+BOM revision fingerprint for a board or schematic archive."""
    if not board_path.exists():
        return None
    if pcb_index is not None:
        proj = read_project(board_path, pcb_index)
        return proj.handle_revision
    if board_path.is_file() and board_path.suffix.lower() in {".esch2", ".kicad_sch"}:
        return hashlib.sha256(board_path.read_bytes()).hexdigest()
    board = pipeline.load_board_cached(board_path, force_refresh=refresh)
    return pipeline.compute_board_revision_fingerprint(board)


def load_board_for_scope(
    board_path: Path,
    *,
    pcb_index: int | None = None,
) -> BoardGeometry | None:
    """Load `BoardGeometry` for single-PCB or `pcb_index`-scoped multi-PCB projects."""
    if not board_path.exists():
        return None
    if board_path.is_file() and board_path.suffix.lower() in {
        ".esch2",
        ".esch",
        ".kicad_sch",
        ".json",
    }:
        return None
    if pcb_index is not None:
        proj = read_project(board_path, pcb_index)
        if len(proj.documents) >= pcb_index:
            return load_document(proj.path, proj.documents[pcb_index - 1])
        return proj.board
    return pipeline.load_board_cached(board_path)


def resolve_epcb2_file(board_path: Path) -> Path | None:
    """Locate an `.epcb2` file directly or inside an extracted `.eprj3` project directory."""
    if hasattr(pipeline, "resolve_epcb2_file"):
        return pipeline.resolve_epcb2_file(board_path)
    if board_path.is_file() and board_path.suffix.lower() == ".epcb2":
        return board_path
    if board_path.is_dir():
        matches = sorted(board_path.rglob("*.epcb2"))
        if matches:
            return matches[0]
    return None


def run_board_sanity(
    board_path: Path | None = None,
    *,
    with_cli: bool = False,
    stackup_preset: str | None = None,
    list_presets: bool = False,
    layer_count: int | None = None,
) -> dict[str, Any]:
    """Validate board geometry and stackup, or list built-in JLCPCB stackup presets."""
    if hasattr(pipeline, "run_validate"):
        return _call_supported(
            pipeline.run_validate,
            board_path,
            with_cli=with_cli,
            stackup_preset=stackup_preset,
            list_presets=list_presets,
            layer_count=layer_count,
        )

    if list_presets:
        presets = list_stackup_presets(layer_count=layer_count)
        return {
            "count": len(presets),
            "presets": [
                {
                    "id": p.id,
                    "layer_count": p.layer_count,
                    "board_thickness_mm": p.board_thickness_mm,
                    "outer_copper_oz": p.outer_copper_oz,
                    "inner_copper_oz": p.inner_copper_oz,
                    "prepreg_family": p.prepreg_family,
                }
                for p in presets
            ],
        }

    if board_path is None:
        raise ValueError("board_path is required unless list_presets=True.")

    board = load_board(board_path)
    bbox = board.bounding_box_mm()
    result: dict[str, Any] = {
        "board_name": board.name,
        "valid_parse": True,
        "copper_layers": len(board.copper_layers()),
        "total_stackup_layers": len(board.stackup),
        "nets": len(board.nets),
        "traces": len(board.traces),
        "vias": len(board.vias),
        "polygons": len(board.polygons),
        "pads": len(board.pads),
        "components": len(board.components),
        "keepouts": len(board.keepouts),
        "bounding_box_mm": (
            [quantize_float(v, PREC_MM) for v in bbox] if bbox is not None else None
        ),
    }
    if board.parse_warnings:
        result["parse_warnings"] = list(board.parse_warnings)
    epcb2 = resolve_epcb2_file(board_path)
    if with_cli and epcb2 is not None:
        client = LcedaCliClient()
        try:
            fmt = client.validate_format(epcb2, max_problems=10)
            result["cli_format_validation"] = fmt.to_compact_dict(top_n=10)
        except LcedaCliError as exc:
            result["cli_format_validation"] = {
                "ok": False,
                "error": sanitize_error_text(str(exc)),
            }
    return compact_value(
        result,
        omit_defaults={
            "traces": 0,
            "vias": 0,
            "polygons": 0,
            "pads": 0,
            "components": 0,
            "keepouts": 0,
        },
        keep_keys=frozenset(
            {
                "board_name",
                "valid_parse",
                "copper_layers",
                "total_stackup_layers",
                "nets",
                "cli_format_validation",
                "ok",
            }
        ),
        float_decimals=PREC_MM,
    )


run_validate = run_board_sanity


def run_board_readiness(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Audit missing stackup, interface, and power-intent inputs on a board."""
    merged_cfg = dict(config or {})
    if nets is not None:
        merged_cfg["nets"] = list(nets)
    return file_study(
        board_path,
        action="readiness",
        config=merged_cfg,
        intent_path=intent_path,
        surface=surface,
    )


def run_board_hazards(
    board_path: Path,
    *,
    intent_path: Path | str | None = None,
    nets: Sequence[str] | None = None,
    config: Mapping[str, Any] | None = None,
    surface: str = "mcp",
) -> dict[str, Any]:
    """Inspect copper pour necks, thin remnants, islands, and same-net component bridges."""
    merged_cfg = dict(config or {})
    if nets is not None:
        merged_cfg["nets"] = list(nets)
    return file_study(
        board_path,
        action="hazards",
        config=merged_cfg,
        intent_path=intent_path,
        surface=surface,
    )


def run_board_diff(
    before_board_path: Path,
    after_board_path: Path,
    *,
    expected_prediction: Mapping[str, Any] | None = None,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    include_loop_gnd: bool = False,
    include_return_path: bool = True,
    include_impedance: bool = True,
    max_rails: int = 20,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
    top_n: int = 20,
    out_markdown: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Compare two saved board revisions across rails, return paths, and impedance checks."""
    if not math.isfinite(drop_regression_tol_mv) or drop_regression_tol_mv < 0.0:
        raise ValueError(
            f"drop_regression_tol_mv must be finite and >= 0, got {drop_regression_tol_mv!r}."
        )
    if not math.isfinite(temp_regression_tol_c) or temp_regression_tol_c < 0.0:
        raise ValueError(
            f"temp_regression_tol_c must be finite and >= 0, got {temp_regression_tol_c!r}."
        )
    if top_n < 1:
        raise ValueError(f"top_n must be >= 1, got {top_n!r}.")

    if hasattr(pipeline, "run_board_diff"):
        res = _call_supported(
            pipeline.run_board_diff,
            before_board_path,
            after_board_path,
            expected_prediction=expected_prediction,
            intent_path=intent_path,
            dx_mm=dx_mm,
            coupled=coupled,
            ambient_temp_c=ambient_temp_c,
            include_loop_gnd=include_loop_gnd,
            include_return_path=include_return_path,
            include_impedance=include_impedance,
            max_rails=max_rails,
            drop_regression_tol_mv=drop_regression_tol_mv,
            temp_regression_tol_c=temp_regression_tol_c,
            top_n=top_n,
            out_markdown=out_markdown,
            out_json=out_json,
            pretty=pretty,
        )
        return res.to_compact_dict(top_n=top_n) if hasattr(res, "to_compact_dict") else dict(res)

    before_board = load_board(before_board_path)
    after_board = load_board(after_board_path)
    before_rep = pipeline.scan_all_rails(
        before_board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c if ambient_temp_c is not None else 25.0,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    after_rep = pipeline.scan_all_rails(
        after_board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c if ambient_temp_c is not None else 25.0,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    before_scan = (
        before_rep.to_dict(surface="mcp") if hasattr(before_rep, "to_dict") else dict(before_rep)
    )
    after_scan = (
        after_rep.to_dict(surface="mcp") if hasattr(after_rep, "to_dict") else dict(after_rep)
    )

    before_rp = (
        len(scan_board_return_paths(before_board).crossings) if include_return_path else None
    )
    after_rp = len(scan_board_return_paths(after_board).crossings) if include_return_path else None
    before_imp = scan_board_impedance(before_board).violations_count if include_impedance else None
    after_imp = scan_board_impedance(after_board).violations_count if include_impedance else None

    diff_report = compute_board_diff(
        before_scan,
        after_scan,
        before_board_name=before_board.name,
        after_board_name=after_board.name,
        before_return_crossings=before_rp,
        after_return_crossings=after_rp,
        before_impedance_violations=before_imp,
        after_impedance_violations=after_imp,
        before_parse_warnings=len(before_board.parse_warnings),
        after_parse_warnings=len(after_board.parse_warnings),
        drop_regression_tol_mv=drop_regression_tol_mv,
        temp_regression_tol_c=temp_regression_tol_c,
    )
    result = diff_report.to_compact_dict(top_n=top_n)
    if out_markdown is not None:
        md_text = render_board_diff_markdown(diff_report, max_rows=top_n)
        out_markdown.parent.mkdir(parents=True, exist_ok=True)
        out_markdown.write_text(md_text, encoding="utf-8", newline="\n")
        result["out_markdown"] = normalize_path_str(out_markdown)
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            dumps_canonical(result, pretty=pretty) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        result["out_json"] = normalize_path_str(out_json)
    return result


def run_board_contrast(
    before_board_path: Path,
    after_board_path: Path,
    *,
    out_markdown: Path | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Keep the CLI diff writer's overwrite behavior out of MCP exports."""
    if out_markdown is None:
        return run_board_diff(before_board_path, after_board_path, **options)
    with staged_output(out_markdown) as staged:
        result = run_board_diff(before_board_path, after_board_path, out_markdown=staged, **options)
    result["out_markdown"] = normalize_path_str(out_markdown)
    return result


def run_board_topology(
    board_path: Path,
    *,
    pcb_index: int | None = None,
    project: Project | None = None,
    columns: Sequence[str] | None = None,
    domain: str | None = None,
    view: str | None = None,
    offset: int = 0,
    from_ref: str | None = None,
    to_ref: str | None = None,
    net_filter: str | None = None,
    max_hops: int = 6,
    limit: int = 20,
    include_power_in_query: bool = False,
    decap_proximity_mm: float = DEFAULT_DECAP_PROXIMITY_MM,
    response_detail: str = "compact",
) -> tuple[dict[str, Any], Project, BoardGeometry | None]:
    """Extract power tree, clock tree, data-flow cascades, or paginated topology views."""
    resolved_proj = project.select(pcb_index) if project else read_project(board_path, pcb_index)
    graph, board = resolved_proj.topology_for_radius(decap_proximity_mm)

    params: dict[str, Any] = {
        "max_hops": int(max_hops),
        "limit": int(limit),
        "include_power_in_query": bool(include_power_in_query),
    }
    if domain is not None:
        params["domain"] = domain
    if from_ref is not None:
        params["from_ref"] = from_ref
    if to_ref is not None:
        params["to_ref"] = to_ref
    if net_filter is not None:
        params["net_filter"] = net_filter

    topo = select_topology(graph, view=view, **params)
    result = topology_response(
        topo,
        view=view,
        offset=int(offset),
        columns=list(columns) if columns is not None else None,
        limit=int(limit),
        queried=bool(from_ref or to_ref),
        full=(response_detail == "full"),
    )
    result.update(resolved_proj.topology_scope)
    if result.get("topology_scope") == "project_pages" and board is None:
        try:
            board = resolved_proj.board
        except (ValueError, FileNotFoundError):
            board = None
    return {"ok": True, **result}, resolved_proj, board


def run_board_pinout(
    board_path: Path,
    *,
    pcb_index: int | None = None,
    project: Project | None = None,
    columns: Sequence[str] | None = None,
    designators: Sequence[str] | None = None,
    nets: Sequence[str] | None = None,
    net_class: str | None = None,
    pages: Sequence[str] | None = None,
    view: str | None = None,
    search: str | None = None,
    fmt: str = "compact_json",
    offset: int = 0,
    limit: int = 16,
    include_unconnected: bool = True,
    include_pcb_parity: bool = True,
    out_path: Path | str | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
    response_detail: str = "compact",
) -> tuple[dict[str, Any], Project]:
    """Query or export project schematic/PCB pinout and netlist directories."""
    if columns is not None and out_path is not None:
        raise ValueError("out_path exports the entire project. Use columns without out_path.")

    validated_out = (
        validate_output_path(
            out_path,
            allowed_suffixes=(".json", ".csv"),
            allowed_roots=allowed_output_roots,
        )
        if out_path is not None
        else None
    )

    require_new_output(validated_out)
    resolved_proj = project.select(pcb_index) if project else read_project(board_path, pcb_index)
    index = resolved_proj.pinout(bool(include_pcb_parity))
    netlist = index.netlist

    query_kwargs: dict[str, Any] = {
        "offset": int(offset),
        "limit": int(limit),
        "include_unconnected": bool(include_unconnected),
    }
    if view is not None:
        query_kwargs["view"] = view
    if columns is not None:
        query_kwargs["columns"] = list(columns)
    if designators is not None:
        query_kwargs["designators"] = list(designators)
    if nets is not None:
        query_kwargs["nets"] = list(nets)
    if net_class is not None:
        query_kwargs["net_class"] = net_class
    if pages is not None:
        query_kwargs["pages"] = list(pages)
    if search is not None:
        query_kwargs["search"] = search

    sliced = index.query(
        **query_kwargs,
        fmt=fmt,
        full=(response_detail == "full"),
    )
    if validated_out is not None:
        validated_out.parent.mkdir(parents=True, exist_ok=True)
        content = (
            netlist.to_csv()
            if validated_out.suffix.lower() == ".csv"
            else dumps_canonical(netlist.to_canonical_dict(), pretty=True) + "\n"
        )
        with validated_out.open("x", encoding="utf-8") as target:
            target.write(content)
        sliced["exported_path"] = str(validated_out)
        if isinstance(sliced.get("project_digest"), dict):
            sliced["project_digest"]["content_hash"] = netlist.content_hash

    return {"ok": True, **sliced}, resolved_proj


def _board_list_view(project: Project, options: Mapping[str, Any], full: bool) -> dict[str, Any]:
    extra = set(options) - {"view", "offset", "limit", "search", "columns"}
    if extra:
        raise ValueError(f"Cannot use {sorted(extra)} with view=boards.")
    needle = search_text(options.get("search"))
    entries = [
        [i, doc.title or f"PCB {i}", doc.components, doc.pad_nets]
        for i, doc in enumerate(project.documents, 1)
        if needle in (doc.title or f"PCB {i}").casefold()
    ]
    size = options.get("limit", 16)
    if type(size) is not int or not 1 <= size <= 200:
        raise ValueError("limit must be an integer from 1 to 200.")
    return {
        "ok": True,
        "evaluation_kind": "pcb_documents",
        "board_modified_on_disk": False,
        "selection_required": len(project.documents) > 1,
        **table_page(
            "boards",
            "pcb_index name component_records pad_net_records",
            len(entries),
            entries.__getitem__,
            projection=options.get("columns"),
            offset=options.get("offset", 0),
            limit=size,
            full=full,
        ),
    }


def _local_probe_measurement(
    action: str,
    project: Project,
    options: dict[str, Any],
    other: Project | None,
) -> dict[str, Any]:
    planned = None
    if action == "neighborhood":
        from eprjphys.solvers.board_neighborhood import board_neighborhood, compare_geometry

        if other is not None and "moves" in options:
            from eprjphys.solvers.pad_probes import items
            from eprjphys.solvers.placement_geometry import motions

            options = dict(options)
            planned = motions(project.pads, options.pop("moves"))
            refs = items(options.get("refs", []), "refs", MAX_PARTS)
            selected = [project.pads.part(ref).refdes for ref in refs]
            options["refs"] = list(dict.fromkeys([*selected, *planned]))

        def solve(snapshot: Project) -> dict[str, Any]:
            return board_neighborhood(snapshot.pads, **options)

        compare = compare_geometry
    else:
        from eprjphys.solvers.pad_resistance import compare_resistance, pad_resistance

        def solve(snapshot: Project) -> dict[str, Any]:
            return pad_resistance(snapshot.board, _reuse_port=snapshot.measure_dc_port, **options)

        compare = compare_resistance

    baseline = project.measure(action, options, lambda: solve(project))
    if other is None:
        return baseline
    after = other.measure(action, options, lambda: solve(other))
    result = compare(baseline, after)
    if planned:
        from eprjphys.solvers.pose_check import check_poses

        return check_poses(project.pads, other.pads, planned, result)
    return result


def run_probe(
    action: str,
    path: Path,
    options: Mapping[str, Any],
    *,
    project: Project | None = None,
    after_project: Project | None = None,
    detail: str = "compact",
    compact_comparisons: bool = False,
) -> tuple[dict[str, Any], Project]:
    """Execute file-backed `neighborhood` or `resistance` probe and return `(result, project)`."""
    if action not in PROBE_FIELDS_BY_ACTION:
        raise ValueError(f"Unknown board probe {action!r}.")

    normalized_detail = "compact" if detail == "standard" else detail
    if normalized_detail not in ("compact", "changes", "full"):
        raise ValueError("response_detail must be compact, standard, changes, or full.")

    allowed_fields = PROBE_FIELDS_BY_ACTION[action]
    extra = set(options) - allowed_fields - {"pcb_index"}
    if extra:
        command = "inspect" if action == "neighborhood" else action
        raise ValueError(f"Unknown {command} options: {sorted(extra)}.")

    if (
        normalized_detail == "changes"
        and not options.get("moves")
        and not options.get("after_board_path")
        and after_project is None
    ):
        required = "moves or after_board_path" if action == "neighborhood" else "after_board_path"
        raise ValueError(f"response_detail=changes requires {required}.")

    config = dict(options)
    selector = config.pop("pcb_index", None)
    directory = action == "neighborhood" and (
        bool(config.keys() & PROBE_INDEX_KEYS)
        or not any(config.get(k) for k in ("refs", "pairs", "moves"))
    )
    if directory:
        if "pad_names" in config:
            config.setdefault("view", "pads")
        if "kinds" in config:
            config.setdefault("view", "features")
        if config.get("include_feature_counts"):
            config.setdefault("view", "space")

    resolved_project = project.select(selector) if project else read_project(path, selector)
    if action == "neighborhood" and (
        config.get("view") == "boards"
        or (
            config.keys() <= {"limit", "offset", "columns"}
            and not resolved_project.pcb_index
            and len(resolved_project.documents) > 1
        )
    ):
        return (
            _board_list_view(resolved_project, config, normalized_detail == "full"),
            resolved_project,
        )

    resolved_project.require_single()
    board = resolved_project.board
    result: dict[str, Any] = {
        "ok": True,
        "board_name": board.name,
        "board_modified_on_disk": False,
        **resolved_project.scope,
    }

    if directory:
        local_only = config.keys() - PROBE_INDEX_KEYS - {"refs", "limit"}
        if local_only:
            raise ValueError(
                f"Local options {sorted(local_only)} cannot be used with a directory. "
                "Use limit for index rows, or refs, pairs or moves for local measurements."
            )
        if "limit" in config:
            config["page_size"] = config.pop("limit")
        result.update(
            resolved_project.directory.query(**config, full=(normalized_detail == "full"))
        )
        result = finish_page(result, full=(normalized_detail == "full"))
    else:
        other: Project | None = None
        if after_project is not None:
            config.pop("after_board_path", None)
            index = config.pop("after_pcb_index", None)
            other = after_project.select(index)
            other.require_single("after_pcb_index")
            result["board_changed"] = resolved_project.revision != other.revision
            result["after_board_name"] = other.board.name
            if other.pcb_index:
                result["after_pcb_index"] = other.pcb_index
        elif "after_board_path" in config:
            after_path = config.pop("after_board_path")
            if not isinstance(after_path, str) or not after_path.strip():
                raise ValueError("after_board_path must name a saved board.")
            index = config.pop("after_pcb_index", None)
            other = read_project(Path(after_path), index)
            other.require_single("after_pcb_index")
            result["board_changed"] = resolved_project.revision != other.revision
            result["after_board_name"] = other.board.name
            if other.pcb_index:
                result["after_pcb_index"] = other.pcb_index
        elif "after_pcb_index" in config:
            raise ValueError("after_pcb_index requires after_board_path.")

        result.update(_local_probe_measurement(action, resolved_project, config, other))
        if normalized_detail == "changes" or (
            compact_comparisons and normalized_detail != "full" and "baseline" in result
        ):
            result = compact_probe(result, changes_only=(normalized_detail == "changes"))

    get_telemetry_tracker().track("solver." + action, surface="solver", status="ok")
    return result, resolved_project


def run_board_neighborhood(
    board_path: Path,
    options: Mapping[str, Any],
    *,
    project: Project | None = None,
    after_project: Project | None = None,
    response_detail: str = "compact",
    compact_comparisons: bool = False,
) -> tuple[dict[str, Any], Project]:
    """Run saved-PCB component/pad/feature directory or local placement/move neighborhood probe."""
    return run_probe(
        "neighborhood",
        board_path,
        options,
        project=project,
        after_project=after_project,
        detail=response_detail,
        compact_comparisons=compact_comparisons,
    )


__all__ = [
    "DEFAULT_GRID_CELLS",
    "FEATURE_KINDS",
    "MAX_GRID_CELLS",
    "MAX_PAIRS",
    "MAX_PARTS",
    "NEIGHBORHOOD_OPTION_KEYS",
    "PROBE_FIELDS_BY_ACTION",
    "PROBE_INDEX_KEYS",
    "RESISTANCE_OPTION_KEYS",
    "VIEWS",
    "compute_board_snapshot_fingerprint",
    "load_board_for_scope",
    "resolve_epcb2_file",
    "run_board_contrast",
    "run_board_diff",
    "run_board_hazards",
    "run_board_neighborhood",
    "run_board_pinout",
    "run_board_readiness",
    "run_board_sanity",
    "run_board_topology",
    "run_probe",
    "run_validate",
    "validate_output_path",
]
