"""Standalone CLI entry point for EprjPhys multiphysics benchmarks & board tools.

Usage:
    python -m eprjphys.services.multiphysics_cli benchmark [--format md|json]
    python -m eprjphys.services.multiphysics_cli fixtures [--dir PATH] [--format md|json]
    python -m eprjphys.services.multiphysics_cli voxel BOARD_PATH [--power-w W] [--format json]
    python -m eprjphys.services.multiphysics_cli dc-ir BOARD_PATH [--current-a A] [--ports-json JSON]
    python -m eprjphys.services.multiphysics_cli report BOARD_PATH [--format md|json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_3d_multiphysics_bundle import run_board_3d_multiphysics_bundle
from eprjphys.services.board_full_signoff_report import generate_board_full_signoff_report
from eprjphys.services.board_regression_harness import run_public_fixture_regression_harness
from eprjphys.services.board_revision_3d_compare import compare_board_revisions_3d
from eprjphys.services.board_thermal_redesign_advisor import run_board_thermal_redesign_advisor
from eprjphys.services.board_voxel_3d_compact_rc import extract_board_voxel_3d_compact_rc
from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_dc_ir,
    solve_board_voxel_3d_electrothermal,
)
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_hotspot_sensitivity import (
    compute_board_voxel_3d_hotspot_sensitivity,
)
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.services.board_voxel_3d_vtk_export import export_board_voxel_3d_vtk
from eprjphys.services.power_service import recompute_power_multiphysics_case
from eprjphys.solvers.multiphysics_core.benchmark_report import (
    format_benchmark_json,
    format_benchmark_markdown,
)
from eprjphys.solvers.multiphysics_core.benchmark_suite import run_multiphysics_benchmark_suite


def _load_json_value(raw: str | None) -> Any:
    if raw is None:
        return None
    txt = raw.strip()
    if not txt:
        return None
    if txt.startswith(("[", "{")):
        return json.loads(txt)
    return json.loads(Path(txt).read_text(encoding="utf-8-sig"))


def _write_case_bundle(path: str | None, rep: dict[str, Any]) -> None:
    if not path:
        return
    spec = rep.get("case_spec")
    if not isinstance(spec, dict):
        return
    digest = rep.get("case_digest") or spec.get("case_digest")
    inner = rep.get("result") if isinstance(rep.get("result"), dict) else rep
    metric_keys = (
        "peak_temp_c",
        "temp_rise_k",
        "t_rise_k",
        "t_max_voxel_c",
        "t_end_max_c",
        "t_max_c",
        "v_drop_v",
        "v_drop_hot_v",
        "r_dc_ohm",
        "r_hot_ohm",
        "p_joule_w",
        "total_power_w",
        "energy_err_rel",
        "kcl_err_rel",
        "converged",
    )
    summary = {k: inner[k] for k in metric_keys if k in inner and inner[k] is not None}
    if "steady" in rep and "electrothermal" in rep and isinstance(rep.get("steady"), dict):
        st = rep["steady"]
        tr = rep.get("transient") if isinstance(rep.get("transient"), dict) else {}
        et = rep["electrothermal"] if isinstance(rep.get("electrothermal"), dict) else {}
        if st.get("t_max_voxel_c") is not None:
            summary.setdefault("t_max_voxel_c", st["t_max_voxel_c"])
            summary.setdefault("peak_temp_c", st["t_max_voxel_c"])
        if tr.get("t_end_max_c") is not None:
            summary.setdefault("t_end_max_c", tr["t_end_max_c"])
        if et.get("t_max_c") is not None:
            summary.setdefault("t_max_c", et["t_max_c"])
        if et.get("v_drop_hot_v") is not None:
            summary.setdefault("v_drop_hot_v", et["v_drop_hot_v"])
            summary.setdefault("v_drop_v", et["v_drop_hot_v"])
        if et.get("r_hot_ohm") is not None:
            summary.setdefault("r_hot_ohm", et["r_hot_ohm"])
            summary.setdefault("r_dc_ohm", et["r_hot_ohm"])
        if et.get("p_joule_w") is not None:
            summary.setdefault("p_joule_w", et["p_joule_w"])
        if st.get("energy_err_rel") is not None:
            summary.setdefault("energy_err_rel", st["energy_err_rel"])
        if et.get("kcl_err_rel") is not None:
            summary.setdefault("kcl_err_rel", et["kcl_err_rel"])
        if "all_passed" in rep:
            summary.setdefault("converged", bool(rep["all_passed"]))
    bundle = {
        "schema_version": "eprjphys.multiphysics_case_bundle.v1",
        "case_digest": digest,
        "case_spec": spec,
        "result_summary": summary,
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m eprjphys.services.multiphysics_cli",
        description="Run EprjPhys multiphysics verification suites and real-board analyses.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_bench = sub.add_parser("benchmark", help="Run canonical multiphysics benchmark suite.")
    p_bench.add_argument("--format", choices=("md", "json"), default="md")

    p_fix = sub.add_parser("fixtures", help="Run regression harness over public PCB/STEP fixtures.")
    p_fix.add_argument("--dir", default="tests/fixtures/public")
    p_fix.add_argument("--format", choices=("md", "json"), default="md")

    p_vox = sub.add_parser("voxel", help="Voxelize real PCB and solve 3D anisotropic thermal FVM.")
    p_vox.add_argument("board_path")
    p_vox.add_argument("--power-w", type=float, default=3.0)
    p_vox.add_argument("--nx", type=int, default=24)
    p_vox.add_argument("--ny", type=int, default=24)
    p_vox.add_argument("--case-in", default=None)
    p_vox.add_argument("--case-out", default=None)
    p_vox.add_argument("--format", choices=("json",), default="json")

    p_vtr = sub.add_parser("voxel-transient", help="Run 3D transient PCB voxel thermal solve.")
    p_vtr.add_argument("board_path")
    p_vtr.add_argument("--power-w", type=float, default=3.0)
    p_vtr.add_argument("--t-end-s", type=float, default=12.0)
    p_vtr.add_argument("--case-in", default=None)
    p_vtr.add_argument("--case-out", default=None)

    p_dc = sub.add_parser("dc-ir", help="Run standalone 3D DC IR drop PCB voxel solve.")
    p_dc.add_argument("board_path")
    p_dc.add_argument("--current-a", type=float, default=2.0)
    p_dc.add_argument("--nx", type=int, default=16)
    p_dc.add_argument("--ny", type=int, default=16)
    p_dc.add_argument("--ports-json", default=None)
    p_dc.add_argument("--allow-auto-ports", action="store_true", default=False)
    p_dc.add_argument("--case-in", default=None)
    p_dc.add_argument("--case-out", default=None)
    p_dc.add_argument("--format", choices=("json", "md"), default="json")

    p_vet = sub.add_parser("voxel-et", help="Run 3D coupled electro-thermal PCB voxel solve.")
    p_vet.add_argument("board_path")
    p_vet.add_argument("--current-a", type=float, default=2.0)
    p_vet.add_argument("--nx", type=int, default=16)
    p_vet.add_argument("--ny", type=int, default=16)
    p_vet.add_argument("--ports-json", default=None)
    p_vet.add_argument("--case-in", default=None)
    p_vet.add_argument("--case-out", default=None)

    p_red = sub.add_parser("redesign", help="Run closed-loop 3D voxel thermal redesign advisor.")
    p_red.add_argument("board_path")
    p_red.add_argument("--power-w", type=float, default=3.0)
    p_red.add_argument("--nx", type=int, default=16)
    p_red.add_argument("--ny", type=int, default=16)

    p_vtk = sub.add_parser("voxel-vtk", help="Export real-board 3D voxel thermal field to VTK.")
    p_vtk.add_argument("board_path")
    p_vtk.add_argument("--output", required=True)
    p_vtk.add_argument("--nx", type=int, default=16)
    p_vtk.add_argument("--ny", type=int, default=16)

    p_rep = sub.add_parser("report", help="Generate multi-physics signoff report for a real PCB.")
    p_rep.add_argument("board_path")
    p_rep.add_argument("--format", choices=("md", "json"), default="md")

    p_b3d = sub.add_parser("bundle3d", help="Run unified 3D multiphysics bundle on a real PCB.")
    p_b3d.add_argument("board_path")
    p_b3d.add_argument("--nx", type=int, default=12)
    p_b3d.add_argument("--ny", type=int, default=12)
    p_b3d.add_argument("--case-in", default=None)
    p_b3d.add_argument("--case-out", default=None)
    p_b3d.add_argument("--format", choices=("md", "json"), default="md")

    p_cmp = sub.add_parser(
        "compare", help="Compare two PCB revisions across 3D voxel thermal/ET engines."
    )
    p_cmp.add_argument("board_a")
    p_cmp.add_argument("board_b")
    p_cmp.add_argument("--nx", type=int, default=12)
    p_cmp.add_argument("--ny", type=int, default=12)
    p_cmp.add_argument("--power-w", type=float, default=3.0)
    p_cmp.add_argument("--current-a", type=float, default=2.0)
    p_cmp.add_argument("--format", choices=("md", "json"), default="md")

    p_gci = sub.add_parser(
        "voxel-gci", help="Run 3-level 3D voxel thermal grid-convergence study on a PCB."
    )
    p_gci.add_argument("board_path")
    p_gci.add_argument("--power-w", type=float, default=3.0)
    p_gci.add_argument("--format", choices=("md", "json"), default="md")

    p_rc = sub.add_parser(
        "voxel-rc", help="Extract Foster/Cauer compact thermal RC SPICE model from a PCB."
    )
    p_rc.add_argument("board_path")
    p_rc.add_argument("--nx", type=int, default=10)
    p_rc.add_argument("--ny", type=int, default=10)
    p_rc.add_argument("--t-end-s", type=float, default=12.0)
    p_rc.add_argument("--n-steps", type=int, default=12)
    p_rc.add_argument("--n-stages", type=int, default=3)
    p_rc.add_argument("--format", choices=("md", "json", "spice"), default="md")

    p_sens = sub.add_parser(
        "voxel-sens", help="Compute 3D discrete-adjoint hotspot thermal sensitivity on a PCB."
    )
    p_sens.add_argument("board_path")
    p_sens.add_argument("--nx", type=int, default=12)
    p_sens.add_argument("--ny", type=int, default=12)
    p_sens.add_argument("--power-w", type=float, default=3.0)
    p_sens.add_argument("--top-k", type=int, default=5)
    p_sens.add_argument("--format", choices=("md", "json"), default="md")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    if args.command == "benchmark":
        rep = run_multiphysics_benchmark_suite()
        print(format_benchmark_markdown(rep) if args.format == "md" else format_benchmark_json(rep))
        return 0 if rep["all_passed"] else 1
    if args.command == "fixtures":
        rep = run_public_fixture_regression_harness(args.dir)
        if args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_passed"] else 1
    if args.command == "voxel":
        if args.case_in:
            rep = recompute_power_multiphysics_case(args.board_path, Path(args.case_in), surface="cli")
            _write_case_bundle(args.case_out, rep)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep.get("ok") and rep.get("converged", True) else 1
        rep = solve_board_voxel_3d_thermal(
            args.board_path, nx=args.nx, ny=args.ny, power_w=args.power_w
        )
        _write_case_bundle(args.case_out, rep)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "voxel-transient":
        if args.case_in:
            rep = recompute_power_multiphysics_case(args.board_path, Path(args.case_in), surface="cli")
            _write_case_bundle(args.case_out, rep)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep.get("ok") and rep.get("converged", True) else 1
        rep = solve_board_voxel_3d_transient(
            args.board_path, power_w=args.power_w, t_end_s=args.t_end_s
        )
        _write_case_bundle(args.case_out, rep)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "dc-ir":
        if args.case_in:
            rep = recompute_power_multiphysics_case(args.board_path, Path(args.case_in), surface="cli")
            _write_case_bundle(args.case_out, rep)
            ok = bool(rep.get("ok") and rep.get("converged", True))
        else:
            ports = _load_json_value(args.ports_json)
            rep = solve_board_voxel_3d_dc_ir(
                args.board_path,
                nx=args.nx,
                ny=args.ny,
                current_a=args.current_a,
                ports=ports,
                allow_auto_ports=bool(args.allow_auto_ports),
            )
            _write_case_bundle(args.case_out, rep)
            ok = bool(rep["provenance"]["conservation"]["passed"])
        if args.format == "md":
            print(
                f"# 3D DC IR Drop — `{rep.get('board')}`\n\n"
                f"- `v_drop_v={rep.get('v_drop_v')}` | `r_dc_ohm={rep.get('r_dc_ohm')}` | "
                f"`kcl_err_rel={rep.get('kcl_err_rel')}` | `passed={ok}`"
            )
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if args.command == "voxel-et":
        if args.case_in:
            rep = recompute_power_multiphysics_case(args.board_path, Path(args.case_in), surface="cli")
            _write_case_bundle(args.case_out, rep)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep.get("ok") and rep.get("converged", True) else 1
        ports = _load_json_value(args.ports_json)
        rep = solve_board_voxel_3d_electrothermal(
            args.board_path,
            nx=args.nx,
            ny=args.ny,
            current_a=args.current_a,
            ports=ports,
            allow_auto_ports=(ports is None),
        )
        _write_case_bundle(args.case_out, rep)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "redesign":
        rep = run_board_thermal_redesign_advisor(
            args.board_path, nx=args.nx, ny=args.ny, power_w=args.power_w
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_conservation_passed"] else 1
    if args.command == "voxel-vtk":
        rep = export_board_voxel_3d_vtk(
            args.board_path, nx=args.nx, ny=args.ny, output_path=args.output
        )
        summary = {k: v for k, v in rep.items() if k != "vtk_text"}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "report":
        rep = generate_board_full_signoff_report(args.board_path)
        print(rep["markdown"] if args.format == "md" else rep["json_text"])
        return 0 if rep["all_conservation_passed"] else 1
    if args.command == "bundle3d":
        if args.case_in:
            rep = recompute_power_multiphysics_case(args.board_path, Path(args.case_in), surface="cli")
            _write_case_bundle(args.case_out, rep)
            if args.format == "md":
                print(
                    f"# 3D Multiphysics Recompute (`{rep.get('workflow')}`) — `{rep.get('board')}`\n"
                    f"- `matches_digest`: `{rep.get('comparison', {}).get('matches_digest')}`"
                )
            else:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0 if rep.get("ok") and rep.get("converged", True) else 1
        rep = run_board_3d_multiphysics_bundle(args.board_path, nx=args.nx, ny=args.ny)
        _write_case_bundle(args.case_out, rep)
        if args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_passed"] else 1
    if args.command == "compare":
        rep = compare_board_revisions_3d(
            args.board_a,
            args.board_b,
            nx=args.nx,
            ny=args.ny,
            power_w=args.power_w,
            current_a=args.current_a,
        )
        if args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_conservation_passed"] else 1
    if args.command == "voxel-gci":
        rep = run_board_voxel_3d_grid_convergence(args.board_path, power_w=args.power_w)
        if args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_conservation_passed"] else 1
    if args.command == "voxel-rc":
        rep = extract_board_voxel_3d_compact_rc(
            args.board_path,
            nx=args.nx,
            ny=args.ny,
            t_end_s=args.t_end_s,
            n_steps=args.n_steps,
            n_stages=args.n_stages,
        )
        if args.format == "spice":
            print(rep["spice_subckt"])
        elif args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_passed"] else 1
    if args.command == "voxel-sens":
        rep = compute_board_voxel_3d_hotspot_sensitivity(
            args.board_path,
            nx=args.nx,
            ny=args.ny,
            power_w=args.power_w,
            top_k=args.top_k,
        )
        if args.format == "md":
            print(rep["markdown"])
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
