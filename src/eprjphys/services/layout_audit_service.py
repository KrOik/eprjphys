"""Transport-agnostic ampacity screening and multi-stage layout-audit services."""

import hashlib
import json
import math
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eprjphys import adapters
from eprjphys.adapters import jlc_schematic
from eprjphys.adapters.kicad_project import resolve_source_path
from eprjphys.core.ir import BoardGeometry
from eprjphys.services.board_service import (
    compute_board_snapshot_fingerprint,
    load_board_for_scope,
    resolve_epcb2_file,
)
from eprjphys.solvers import (
    layout_choice,
    layout_gate,
    layout_recovery,
    native_audit,
)
from eprjphys.solvers.ampacity import positive, screen_board, sheet_ratings
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.copper_loops import check_loops
from eprjphys.solvers.layout_audit import SCHEMA as LAYOUT_AUDIT_SCHEMA
from eprjphys.solvers.layout_audit import audit

CandidateReferenceResolver = Callable[
    [str | Path],
    tuple[dict[str, Any], str, Path | None],
]


@dataclass(slots=True)
class AmpacityScreenResult:
    """Structured result returned by `run_ampacity_screen`."""

    report: dict[str, Any]
    board: BoardGeometry
    exit_code: int


@dataclass(slots=True)
class LayoutAuditResult:
    """Structured result returned by `run_layout_audit`."""

    report: dict[str, Any]
    board: BoardGeometry | None
    exit_code: int


def resolve_audit_board_file(path: Path, *, pcb_index: int | None = None) -> Path:
    """Resolve KiCad project/directory sources to a `.kicad_pcb` when not `pcb_index`-scoped."""
    if pcb_index is None and (
        path.suffix.lower() in {".kicad_pcb", ".kicad_pro"}
        or (
            path.is_dir()
            and (any(path.glob("*.kicad_pcb")) or any(path.glob("*.kicad_pro")))
        )
    ):
        return resolve_source_path(path)
    return path


def load_local_kicad_sheet_ratings(
    board: BoardGeometry,
    base_path: Path,
    sheet_name: str | None,
) -> dict[str, str]:
    """Validate an adjacent `.kicad_sch` basename case-insensitively and read part ratings."""
    if not sheet_name:
        return {}
    if Path(sheet_name).name != sheet_name:
        raise ValueError("sheet must be a local .kicad_sch basename")
    parent_dir = base_path if base_path.is_dir() else base_path.parent
    sheet = parent_dir / sheet_name
    if (
        sheet.name != sheet_name
        or sheet.suffix.lower() != ".kicad_sch"
        or sheet.resolve().parent != parent_dir.resolve()
        or sheet.is_symlink()
    ):
        raise ValueError("sheet must be a local .kicad_sch basename")
    return sheet_ratings(board, sheet)


def _default_clearance(board_path: Path) -> float | None:
    pro = board_path.with_suffix(".kicad_pro")
    if board_path.suffix.lower() != ".kicad_pcb" or not pro.is_file() or pro.is_symlink():
        return None
    try:
        config = json.loads(pro.read_text(encoding="utf-8-sig"))
        rules = config.get("board", {}).get("design_settings", {}).get("rules", {})
        values = [
            rules.get("min_clearance"),
            *(
                r.get("clearance")
                for r in config.get("net_settings", {}).get("classes", [])
                if r.get("name") == "Default"
            ),
        ]
        return max(
            (n for n in values if type(n) in (float, int) and math.isfinite(n) and n > 0),
            default=None,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def resolve_layout_audit_file_reference(
    raw_ref: str | Path,
) -> tuple[dict[str, Any], str, Path | None]:
    """Load and SHA-256 hash a saved layout-audit JSON report from the filesystem."""
    candidate_path = Path(raw_ref)
    digest = native_audit.sha256(candidate_path)
    doc = json.loads(candidate_path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, Mapping):
        raise ValueError(f"Expected JSON object in layout-audit report {str(raw_ref)!r}.")
    return dict(doc), digest, candidate_path


def gate_error_report(exc: Exception) -> dict[str, Any]:
    """Build the canonical unchecked error envelope for `--gate` failures."""
    return dict(
        schema=LAYOUT_AUDIT_SCHEMA,
        status="unchecked",
        gate=dict(
            schema=layout_gate.SCHEMA,
            status="unchecked",
            exit_code=2,
            failure=f"{type(exc).__name__}: {exc}",
        ),
    )


def _load_board(
    src_path: Path,
    *,
    pcb_index: int | None,
    use_cache: bool,
) -> BoardGeometry:
    if use_cache or pcb_index is not None:
        board = load_board_for_scope(src_path, pcb_index=pcb_index)
        if board is None:
            raise ValueError("Selected source does not contain a PCB layout.")
        return board
    return adapters.load_board(src_path)


def _layout_audit_exit_code(
    report: Mapping[str, Any],
    *,
    gate: bool,
    strict: bool,
) -> int:
    if gate:
        return int(report["gate"]["exit_code"])
    if strict:
        decision = report.get("comparison", {}).get("decision")
        choice = report.get("selection", {})
        if (
            report.get("findings")
            or decision in {"keep_baseline", "review_tradeoff", "unsafe_regression"}
            or (choice and (choice["recommended_index"] != 0 or choice["status"] != "selected"))
        ):
            return 1
        if report.get("unknown") or decision == "incomplete":
            return 2
    return 0


def run_ampacity_screen(
    board_path: Path,
    *,
    pcb_index: int | None = None,
    sheet: str | None = None,
    ratings: Mapping[str, float | int | str] | None = None,
    loads: Mapping[str, float | int | str] | None = None,
    paths: Sequence[tuple[str, str, float | int | str]] | None = None,
    rise_c: float | int | str = 10.0,
    copper_um: float | int | str | None = None,
    layer_um: Mapping[str, float | int | str] | None = None,
    plating_um: float | int | str | None = None,
    local_heating: bool = False,
    pulse_current_a: float | int | str | None = None,
    pulse_duration_s: float | int | str | None = None,
    pulse_i2t_a2s: float | int | str | None = None,
    pulse_ambient_c: float | int | str = 25.0,
    pulse_tg_c: float | int | str = 135.0,
    pulse_coupled: bool = True,
    pulse_period_s: float | int | str | None = None,
    pulse_count: int | str | None = None,
    strict: bool = False,
    use_cache: bool = False,
) -> AmpacityScreenResult:
    """Run path-level DC ampacity screening with SHA-256 tamper verification."""
    src_path = resolve_audit_board_file(Path(board_path), pcb_index=pcb_index)
    digest = hashlib.sha256(src_path.read_bytes()).hexdigest() if src_path.is_file() else None
    board_obj = _load_board(src_path, pcb_index=pcb_index, use_cache=use_cache)

    descriptions = load_local_kicad_sheet_ratings(board_obj, src_path, sheet)
    pinout = jlc_schematic.extract_project_pinout(src_path, board=board_obj)
    validated_ratings = {k: positive(v) for k, v in (ratings or {}).items()}
    validated_loads = {k: positive(v) for k, v in (loads or {}).items()}
    validated_layer_um = {k: positive(v) for k, v in (layer_um or {}).items()}
    validated_paths = [(a, b, positive(i)) for a, b, i in (paths or ())]

    screen_kwargs: dict[str, Any] = {}
    if any(
        v is not None
        for v in (pulse_current_a, pulse_duration_s, pulse_i2t_a2s, pulse_period_s, pulse_count)
    ):
        screen_kwargs.update(
            pulse_current_a=positive(pulse_current_a) if pulse_current_a is not None else None,
            pulse_duration_s=positive(pulse_duration_s) if pulse_duration_s is not None else None,
            pulse_i2t_a2s=positive(pulse_i2t_a2s) if pulse_i2t_a2s is not None else None,
            pulse_ambient_c=float(pulse_ambient_c),
            pulse_tg_c=float(pulse_tg_c),
            pulse_coupled=bool(pulse_coupled),
            pulse_period_s=positive(pulse_period_s) if pulse_period_s is not None else None,
            pulse_count=pulse_count,
        )

    report = screen_board(
        board_obj,
        ratings=validated_ratings,
        loads=validated_loads,
        paths=validated_paths,
        rise_c=positive(rise_c),
        copper_um=positive(copper_um) if copper_um is not None else None,
        layer_um=validated_layer_um,
        plating_um=positive(plating_um) if plating_um is not None else None,
        pinout=pinout,
        descriptions=descriptions,
        heating=local_heating,
        **screen_kwargs,
    )
    if digest is not None:
        if hashlib.sha256(src_path.read_bytes()).hexdigest() != digest:
            raise ValueError("board changed during ampacity screen")
        report["board_sha256"] = digest

    status_code = {"pass": 0, "fail": 1, "unknown": 2}[report["status"]]
    exit_code = status_code if strict else 0
    return AmpacityScreenResult(report=report, board=board_obj, exit_code=exit_code)


def run_layout_audit(
    board_path: Path,
    *,
    pcb_index: int | None = None,
    drc_counts: Sequence[int] | None = None,
    baseline: str | Path | None = None,
    candidates: Sequence[str | Path] | None = None,
    functional_loops: Sequence[str] | None = None,
    balanced_vias: bool = False,
    pair_max_vias: int | None = None,
    pair_max_skew_mm: float | None = None,
    search_clearance_mm: float | None = None,
    keep_clear: Sequence[Sequence[str]] | None = None,
    isolate: Sequence[tuple[str, str, float | int | str]] | None = None,
    isolation_mm: float | None = None,
    loop_max_stretch: float | None = None,
    loop_max_length_mm: float | None = None,
    loop_max_area_mm2: float | None = None,
    sensitive: Sequence[str] | None = None,
    emitters: Sequence[str] | None = None,
    sheet: str | None = None,
    ratings: Mapping[str, float | int | str] | None = None,
    loads: Mapping[str, float | int | str] | None = None,
    rise_c: float | int | str = 10.0,
    copper_um: float | int | str | None = None,
    layer_um: Mapping[str, float | int | str] | None = None,
    plating_um: float | int | str | None = None,
    signal_pairs: Sequence[Sequence[str]] | None = None,
    trunks: Sequence[Sequence[str]] | None = None,
    return_paths: Sequence[Sequence[str]] | None = None,
    pair_gap_mm: float | None = None,
    unpaired_mm: float | None = None,
    stub_mm: float | None = None,
    return_gap_mm: float | None = None,
    decap_escape_max_mm: float | None = None,
    paths: Sequence[tuple[str, str, float | int | str]] | None = None,
    local_heating: bool = False,
    fab_gap_mm: float = 0.0,
    courtyard_gap_mm: float = 0.0,
    gate: bool = False,
    resolutions: Path | str | None = None,
    strict: bool = False,
    use_cache: bool = False,
    reference_resolver: CandidateReferenceResolver | None = None,
) -> LayoutAuditResult:
    """Run the multi-stage layout-audit, selection, gate, and recovery pipeline."""
    resolver = reference_resolver or resolve_layout_audit_file_reference
    board_obj: BoardGeometry | None = None

    def _run_report() -> dict[str, Any]:
        nonlocal board_obj
        if resolutions is not None and not gate:
            raise ValueError("--resolutions requires --gate")
        path = resolve_audit_board_file(Path(board_path), pcb_index=pcb_index)
        is_kicad = path.suffix.lower() == ".kicad_pcb"
        if sheet and Path(sheet).name != sheet:
            raise ValueError("sheet must be a local .kicad_sch basename")

        def _compute_digest() -> str:
            if path.is_file():
                return native_audit.sha256(path)
            epcb = resolve_epcb2_file(path)
            if epcb is not None and epcb.is_file():
                return native_audit.sha256(epcb)
            return (
                compute_board_snapshot_fingerprint(
                    path,
                    pcb_index=pcb_index,
                    refresh=True,
                )
                or ""
            )

        digest = _compute_digest()
        inputs = (
            layout_gate.project_hashes(path, sheet)
            if (gate and path.is_file())
            else ({path.name: digest} if gate else {})
        )

        raw_refs: list[str | Path] = ([baseline] if baseline is not None else []) + list(
            candidates or ()
        )
        if len(raw_refs) > 32:
            raise ValueError("at most 32 other candidates")
        resolved_refs = [resolver(item) for item in raw_refs]
        hashes = {f"candidate/{i}": h for i, (_, h, _) in enumerate(resolved_refs, 1)}
        reports = [doc for doc, _, _ in resolved_refs]

        board_obj = _load_board(path, pcb_index=pcb_index, use_cache=use_cache)

        bodies: dict[str, Any] = {}
        root = None
        placement: dict[str, Any] = {}
        if is_kicad:
            root = read_root(path)
            assembly, bodies = check_assembly(
                root,
                board_obj,
                fab_gap=fab_gap_mm,
                courtyard_gap=courtyard_gap_mm,
                placement=placement,
            )
        else:
            assembly = dict(
                status="unchecked",
                findings=[],
                coverage={},
                unknown=["no supported nominal fabrication and courtyard source"],
            )
        loops = check_loops(board_obj, root)
        descriptions = load_local_kicad_sheet_ratings(board_obj, path, sheet)

        validated_ratings = {k: positive(v) for k, v in (ratings or {}).items()}
        validated_loads = {k: positive(v) for k, v in (loads or {}).items()}
        validated_layer_um = {k: positive(v) for k, v in (layer_um or {}).items()}
        validated_rise_c = positive(rise_c)
        metal = dict(
            copper_um=positive(copper_um) if copper_um is not None else None,
            layer_um=validated_layer_um,
            plating_um=positive(plating_um) if plating_um is not None else None,
        )
        routing = dict(
            pairs=[list(p) for p in (signal_pairs or ())],
            trunks=[list(t) for t in (trunks or ())],
            returns=[list(r) for r in (return_paths or ())],
            gap=pair_gap_mm,
            unpaired=unpaired_mm,
            stub=stub_mm,
            return_gap=return_gap_mm,
            balanced_vias=balanced_vias,
            max_vias=pair_max_vias,
            max_skew=pair_max_skew_mm,
            search_clearance=(
                search_clearance_mm
                if search_clearance_mm is not None
                else _default_clearance(path)
            ),
        )
        result = audit(
            board_obj,
            bodies=bodies,
            sensitive=list(sensitive or ()),
            emitters=list(emitters or ()),
            ratings=validated_ratings,
            loads=validated_loads,
            rise_c=validated_rise_c,
            descriptions=descriptions,
            assembly=assembly,
            copper_loops=loops,
            placement=placement,
            heating=local_heating,
            paths=[(a, b, positive(i)) for a, b, i in (paths or ())],
            metal=metal,
            routing=routing,
            space_options=dict(
                keep_clear=[list(p) for p in (keep_clear or ())],
                isolate=[[a, b, positive(n)] for a, b, n in (isolate or ())],
                isolation_mm=isolation_mm,
            ),
            loop_options=dict(
                loops=list(functional_loops or ()),
                max_length=loop_max_length_mm,
                max_area=loop_max_area_mm2,
                max_stretch=loop_max_stretch,
            ),
            decap_escape_max_mm=decap_escape_max_mm,
            baseline=reports[0] if baseline is not None else None,
        )
        result["board_sha256"] = digest
        if gate:
            if result["ampacity"] is None:
                # Retain the same empty automatic current screen as the standalone
                # CLI. A non-power fragment still requires a documented scope review.
                result["ampacity"] = screen_board(
                    board_obj,
                    rise_c=validated_rise_c,
                    heating=local_heating,
                    descriptions=descriptions,
                    **metal,
                )
            try:
                if root is None:
                    raise ValueError("native cross-check requires KiCad PCB")
                result["native_drc"] = native_audit.native_check(path, root, assembly)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                result["native_drc"] = dict(status="unchecked", failure=str(exc))
        else:
            result["native_drc"] = dict(status="unchecked")

        if reports:
            result["selection"] = layout_choice.select(result, reports)
            rechecked_hashes = {
                f"candidate/{i}": (native_audit.sha256(p) if p is not None else h)
                for i, (_, h, p) in enumerate(resolved_refs, 1)
            }
            if rechecked_hashes != hashes:
                raise ValueError("candidate changed during audit")

        if gate:
            res_path = Path(resolutions) if resolutions is not None else None
            result["gate"] = layout_gate.evaluate(
                result,
                inputs | hashes,
                resolutions=res_path,
            )
            result["status"] = result["gate"]["status"]
        else:
            result["gate"] = dict(status="unchecked", reason="run --gate before handoff")

        if reports or drc_counts is not None:
            result["recovery"] = layout_recovery.review_iteration(
                result,
                reports[0] if baseline is not None else None,
                drc_counts=list(drc_counts) if drc_counts is not None else None,
            )
        if _compute_digest() != digest or (
            gate and path.is_file() and inputs != layout_gate.project_hashes(path, sheet)
        ):
            raise ValueError("board or project changed during audit")
        return result

    try:
        report = _run_report()
    except Exception as exc:
        if not gate:
            raise
        report = gate_error_report(exc)

    exit_code = _layout_audit_exit_code(report, gate=gate, strict=strict)
    return LayoutAuditResult(report=report, board=board_obj, exit_code=exit_code)


__all__ = [
    "AmpacityScreenResult",
    "CandidateReferenceResolver",
    "LayoutAuditResult",
    "_default_clearance",
    "gate_error_report",
    "load_local_kicad_sheet_ratings",
    "resolve_audit_board_file",
    "resolve_layout_audit_file_reference",
    "run_ampacity_screen",
    "run_layout_audit",
]
