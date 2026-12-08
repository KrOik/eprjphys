"""Command-line interface for EprjPhys (CLI-first entry point)."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.core.intent import draft_power_intent_from_netlist, dump_power_intent
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.solvers.analytical import trace_ir_drop_and_power
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal


def _cmd_doctor() -> dict[str, Any]:
    optional_pkgs = ("scikit_fem", "skfem", "pyamg", "pyclipper")
    installed = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "shapely", "yaml", *optional_pkgs)
    }
    cli = inspect_lceda_cli()
    return {
        "version": __version__,
        "packages": {
            "numpy": installed["numpy"],
            "scipy": installed["scipy"],
            "shapely": installed["shapely"],
            "pyyaml": installed["yaml"],
            "scikit_fem": installed["skfem"] or installed["scikit_fem"],
            "pyamg": installed["pyamg"],
            "pyclipper": installed["pyclipper"],
        },
        "lceda_cli": {
            "available": cli.available,
            "version": cli.version_text,
            "meets_minimum": cli.meets_minimum,
            "note": cli.note,
        },
    }


def _cmd_bench() -> dict[str, Any]:
    """Run the 1 oz straight copper trace analytical vs FVM benchmark."""
    nx, ny = 51, 5
    length_mm, width_mm, current_a = 50.0, 2.0, 3.0
    dx_m = mm_to_m(length_mm) / (nx - 1)
    dy_m = mm_to_m(width_mm) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(mm_to_m(length_mm), mm_to_m(width_mm), thickness_m, current_a)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)
    et = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a,
        r_theta_c_per_w=25.0,
        ambient_temp_c=25.0,
    )

    rel_err_pct = abs(fvm.sink_avg_ir_drop_v - exact.voltage_drop_v) / exact.voltage_drop_v * 100.0
    return {
        "benchmark": "1oz_straight_trace_50mm_x_2mm_3A",
        "analytical_ir_drop_mv": round(exact.voltage_drop_v * 1e3, 4),
        "fvm_ir_drop_mv": round(fvm.sink_avg_ir_drop_v * 1e3, 4),
        "relative_error_pct": round(rel_err_pct, 6),
        "electro_thermal_converged": et.converged,
        "electro_thermal_iterations": et.iterations,
        "steady_temp_c": round(et.steady_temp_c, 3),
    }


def _cmd_draft_intent(netlist_json: Path, output_yaml: Path) -> dict[str, Any]:
    net_map = json.loads(netlist_json.read_text(encoding="utf-8"))
    if not isinstance(net_map, dict):
        raise ValueError("Netlist JSON must map net names to lists of component designators.")
    intent = draft_power_intent_from_netlist(net_map)
    dump_power_intent(intent, output_yaml)
    return {
        "output": str(output_yaml),
        "rails_drafted": len(intent.rails),
        "ground_nets": intent.ground_nets,
        "unconfirmed_count": intent.unconfirmed_count(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eprjphys",
        description="Deterministic board-level electro-thermal and return-path pre-check CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="Print package version.")
    sub.add_parser("doctor", help="Inspect solver stack and lceda-pro CLI availability.")
    sub.add_parser("bench", help="Run built-in analytical vs FVM self-check benchmark.")

    draft = sub.add_parser("draft-intent", help="Draft power-intent.yaml from a netlist JSON.")
    draft.add_argument("netlist", type=Path, help="Input JSON mapping net -> [refdes, ...].")
    draft.add_argument("-o", "--output", type=Path, required=True, help="Output YAML path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "doctor":
        print(json.dumps(_cmd_doctor(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "bench":
        print(json.dumps(_cmd_bench(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "draft-intent":
        result = _cmd_draft_intent(args.netlist, args.output)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    return 1
