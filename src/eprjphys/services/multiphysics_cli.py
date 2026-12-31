"""Standalone CLI entry point for EprjPhys multiphysics benchmarks & board tools.

Usage:
    python -m eprjphys.services.multiphysics_cli benchmark [--format md|json]
    python -m eprjphys.services.multiphysics_cli fixtures [--dir PATH] [--format md|json]
    python -m eprjphys.services.multiphysics_cli voxel BOARD_PATH [--power-w W] [--format json]
    python -m eprjphys.services.multiphysics_cli report BOARD_PATH [--format md|json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from eprjphys.services.board_3d_multiphysics_bundle import run_board_3d_multiphysics_bundle
from eprjphys.services.board_full_signoff_report import generate_board_full_signoff_report
from eprjphys.services.board_regression_harness import run_public_fixture_regression_harness
from eprjphys.services.board_revision_3d_compare import compare_board_revisions_3d
from eprjphys.services.board_thermal_redesign_advisor import run_board_thermal_redesign_advisor
from eprjphys.services.board_voxel_3d_compact_rc import extract_board_voxel_3d_compact_rc
from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_hotspot_sensitivity import (
    compute_board_voxel_3d_hotspot_sensitivity,
)
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.services.board_voxel_3d_vtk_export import export_board_voxel_3d_vtk
from eprjphys.solvers.multiphysics_core.benchmark_report import (
    format_benchmark_json,
    format_benchmark_markdown,
)
from eprjphys.solvers.multiphysics_core.benchmark_suite import run_multiphysics_benchmark_suite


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
    p_vox.add_argument("--format", choices=("json",), default="json")

    p_vtr = sub.add_parser("voxel-transient", help="Run 3D transient PCB voxel thermal solve.")
    p_vtr.add_argument("board_path")
    p_vtr.add_argument("--power-w", type=float, default=3.0)
    p_vtr.add_argument("--t-end-s", type=float, default=12.0)

    p_vet = sub.add_parser("voxel-et", help="Run 3D coupled electro-thermal PCB voxel solve.")
    p_vet.add_argument("board_path")
    p_vet.add_argument("--current-a", type=float, default=2.0)
    p_vet.add_argument("--nx", type=int, default=16)
    p_vet.add_argument("--ny", type=int, default=16)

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
        rep = solve_board_voxel_3d_thermal(
            args.board_path, nx=args.nx, ny=args.ny, power_w=args.power_w
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "voxel-transient":
        rep = solve_board_voxel_3d_transient(
            args.board_path, power_w=args.power_w, t_end_s=args.t_end_s
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["provenance"]["conservation"]["passed"] else 1
    if args.command == "voxel-et":
        rep = solve_board_voxel_3d_electrothermal(
            args.board_path, nx=args.nx, ny=args.ny, current_a=args.current_a
        )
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
        rep = run_board_3d_multiphysics_bundle(args.board_path, nx=args.nx, ny=args.ny)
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
