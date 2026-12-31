"""Performance, RSS memory, stage-timing, and pre-run budget benchmark for 3D voxel multiphysics.

Pins single-thread BLAS/OMP environment variables before importing numeric
libraries, measures cold-start subprocess execution, warmup + timed runs
across steady_thermal / transient_thermal / dc_ir / electrothermal / bundle3d,
splits stage timings (parse / mesh / source / assemble_solve / serialize),
verifies MemoryBudgetExceededError and low_precision_opt_in pre-allocation
controls, and compares results against a baseline JSON when supplied.
"""

from __future__ import annotations

import os

for _THREAD_ENV_VAR in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[_THREAD_ENV_VAR] = "1"
os.environ.setdefault("DO_NOT_TRACK", "1")

import argparse
import csv
import json
import resource
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from eprjphys.services.board_3d_multiphysics_bundle import run_board_3d_multiphysics_bundle
from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    MemoryBudgetExceededError,
)
from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_dc_ir,
    solve_board_voxel_3d_electrothermal,
)
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient

REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_PUBLIC_BOARDS: dict[str, Path] = {
    "mini_2layer.epro2": REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2",
    "mini_4layer.eprj3": REPO_ROOT / "tests" / "fixtures" / "public" / "mini_4layer.eprj3",
    "daplink_sanitized.epro2": (
        REPO_ROOT / "tests" / "fixtures" / "public" / "tutorial_demo" / "daplink_sanitized.epro2"
    ),
}

DAPLINK_3V3_PORTS: list[dict[str, Any]] = [
    {
        "id": "src_u2_3v3",
        "kind": "source",
        "net": "+3V3",
        "layer": "Inner2_PWR",
        "x_mm": 13.716,
        "y_mm": 15.24,
        "radius_mm": 0.5,
        "refdes": "U2",
    },
    {
        "id": "snk_j2_3v3",
        "kind": "sink",
        "net": "+3V3",
        "layer": "Inner2_PWR",
        "x_mm": 44.196,
        "y_mm": 15.24,
        "radius_mm": 0.5,
        "refdes": "J2",
    },
]

CSV_FIELDNAMES: list[str] = [
    "board",
    "op",
    "kind",
    "runs",
    "warmup",
    "median_s",
    "min_s",
    "max_s",
    "mean_s",
    "serialize_median_s",
    "parse_s",
    "mesh_s",
    "source_s",
    "assemble_solve_s",
    "peak_rss_mb",
    "current_rss_mb",
    "baseline_median_s",
    "median_delta_pct",
    "median_flag_gt_10pct",
    "baseline_rss_mb",
    "rss_delta_pct",
    "rss_flag_gt_10pct",
    "converged",
    "status",
    "notes",
]


def _process_tree_rss_mb() -> tuple[float, float]:
    """Return (current_process_tree_rss_mb, peak_self_plus_children_ru_maxrss_mb)."""
    proc = psutil.Process()
    rss_bytes = int(proc.memory_info().rss)
    for child in proc.children(recursive=True):
        try:
            rss_bytes += int(child.memory_info().rss)
        except psutil.NoSuchProcess:
            pass
    self_ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_ru = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    # On Linux ru_maxrss is reported in KiB
    peak_mb = max(float(self_ru), float(child_ru), rss_bytes / 1024.0) / 1024.0
    return round(rss_bytes / (1024.0 * 1024.0), 3), round(peak_mb, 3)


def _extract_stage_timings(result: dict[str, Any], serialize_s: float) -> dict[str, float]:
    st = result.get("stage_timings_s")
    if not isinstance(st, dict):
        # bundle3d aggregates 7 sub-engines; sum steady/trans/et where present
        steady = result.get("steady") if isinstance(result.get("steady"), dict) else {}
        st = steady.get("stage_timings_s") if isinstance(steady.get("stage_timings_s"), dict) else {}
    parse_s = float(st.get("load_and_stackup", 0.0) or 0.0)
    mesh_s = float(st.get("voxel_masks", 0.0) or 0.0)
    source_s = float(st.get("heat_source_raster", 0.0) or 0.0)
    asm_solve_s = float(
        st.get("assemble_and_solve")
        or st.get("time_integration")
        or st.get("solve_dc_ir")
        or st.get("picard_solve")
        or 0.0
    )
    return {
        "parse_s": round(parse_s, 6),
        "mesh_s": round(mesh_s, 6),
        "source_s": round(source_s, 6),
        "assemble_solve_s": round(asm_solve_s, 6),
        "serialize_s": round(float(serialize_s), 6),
    }


def _run_cold_start_subprocess(board_path: Path, *, nx: int = 16, ny: int = 16) -> dict[str, Any]:
    """Run a fresh Python subprocess to capture true cold-start wall time and RSS."""
    code = (
        "import json, resource, time, psutil; "
        "t0 = time.perf_counter(); "
        "from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal; "
        "t_imp = time.perf_counter() - t0; "
        f"res = solve_board_voxel_3d_thermal({str(board_path)!r}, nx={nx}, ny={ny}, demo_synthetic=True); "
        "t1 = time.perf_counter(); "
        "payload = json.dumps(res, ensure_ascii=False); "
        "t_ser = time.perf_counter() - t1; "
        "rss_mb = psutil.Process().memory_info().rss / (1024.0 * 1024.0); "
        "peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0; "
        "print(json.dumps({"
        "'import_s': round(t_imp, 6), "
        "'solve_total_s': round(time.perf_counter() - t0 - t_ser - t_imp, 6), "
        "'serialize_s': round(t_ser, 6), "
        "'inner_wall_s': round(time.perf_counter() - t0, 6), "
        "'stage_timings_s': res.get('stage_timings_s', {}), "
        "'converged': bool(res.get('converged', False)), "
        "'rss_mb': round(rss_mb, 3), "
        "'peak_rss_mb': round(peak_mb, 3)"
        "}))"
    )
    env = dict(os.environ)
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[k] = "1"
    env["DO_NOT_TRACK"] = "1"
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    wall_s = time.perf_counter() - t0
    inner = json.loads(proc.stdout.strip().splitlines()[-1])
    st = inner.get("stage_timings_s") or {}
    return {
        "board": board_path.name,
        "op": f"cold_start_steady_{nx}x{ny}",
        "kind": "cold_start",
        "runs": 1,
        "warmup": 0,
        "median_s": round(wall_s, 6),
        "min_s": round(wall_s, 6),
        "max_s": round(wall_s, 6),
        "mean_s": round(wall_s, 6),
        "serialize_median_s": inner["serialize_s"],
        "parse_s": round(float(st.get("load_and_stackup", 0.0) or 0.0), 6),
        "mesh_s": round(float(st.get("voxel_masks", 0.0) or 0.0), 6),
        "source_s": round(float(st.get("heat_source_raster", 0.0) or 0.0), 6),
        "assemble_solve_s": round(float(st.get("assemble_and_solve", 0.0) or 0.0), 6),
        "peak_rss_mb": inner["peak_rss_mb"],
        "current_rss_mb": inner["rss_mb"],
        "baseline_median_s": None,
        "median_delta_pct": None,
        "median_flag_gt_10pct": False,
        "baseline_rss_mb": None,
        "rss_delta_pct": None,
        "rss_flag_gt_10pct": False,
        "converged": bool(inner["converged"]),
        "status": "PASS" if inner["converged"] else "FAIL",
        "notes": (
            f"subprocess import_s={inner['import_s']:.4f}, "
            f"inner_wall_s={inner['inner_wall_s']:.4f}"
        ),
    }


def _benchmark_operation(
    board_name: str,
    op_name: str,
    fn: Callable[[], dict[str, Any]],
    *,
    warmup: int = 1,
    runs: int = 5,
    baseline_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run warmup + N timed runs and compare against baseline_entry if available."""
    for _ in range(max(warmup, 0)):
        _ = fn()

    solve_times: list[float] = []
    ser_times: list[float] = []
    stages: list[dict[str, float]] = []
    last_res: dict[str, Any] = {}
    all_converged = True

    for _ in range(max(runs, 1)):
        t0 = time.perf_counter()
        res = fn()
        t1 = time.perf_counter()
        _ = json.dumps(res, ensure_ascii=False)
        t2 = time.perf_counter()
        solve_times.append(t1 - t0)
        ser_times.append(t2 - t1)
        stages.append(_extract_stage_timings(res, t2 - t1))
        last_res = res
        conv = res.get("converged")
        if conv is None:
            conv = res.get("all_passed", True)
        if not bool(conv):
            all_converged = False

    cur_rss_mb, peak_rss_mb = _process_tree_rss_mb()
    median_s = round(statistics.median(solve_times), 6)
    min_s = round(min(solve_times), 6)
    max_s = round(max(solve_times), 6)
    mean_s = round(statistics.mean(solve_times), 6)
    ser_med_s = round(statistics.median(ser_times), 6)

    base_med = None
    med_delta_pct = None
    med_flag = False
    base_rss = None
    rss_delta_pct = None
    rss_flag = False
    if baseline_entry is not None:
        raw_base_t = baseline_entry.get("median_s", baseline_entry.get("elapsed_s"))
        if raw_base_t is not None and float(raw_base_t) > 0.0:
            base_med = round(float(raw_base_t), 6)
            med_delta_pct = round(((median_s - base_med) / base_med) * 100.0, 2)
            med_flag = med_delta_pct > 10.0
        raw_base_rss = baseline_entry.get("rss_mb")
        if raw_base_rss is not None and float(raw_base_rss) > 0.0:
            base_rss = round(float(raw_base_rss), 3)
            rss_delta_pct = round(((peak_rss_mb - base_rss) / base_rss) * 100.0, 2)
            rss_flag = rss_delta_pct > 10.0

    status = "PASS" if all_converged else "FAIL"
    notes_parts = [f"grid={last_res.get('grid', 'bundle')}"]
    if med_flag:
        notes_parts.append(f"median_delta={med_delta_pct:+.1f}%>10%")
    if rss_flag:
        notes_parts.append(f"rss_delta={rss_delta_pct:+.1f}%>10%")

    return {
        "board": board_name,
        "op": op_name,
        "kind": "warm_timed",
        "runs": int(runs),
        "warmup": int(warmup),
        "median_s": median_s,
        "min_s": min_s,
        "max_s": max_s,
        "mean_s": mean_s,
        "serialize_median_s": ser_med_s,
        "parse_s": round(statistics.median(s["parse_s"] for s in stages), 6),
        "mesh_s": round(statistics.median(s["mesh_s"] for s in stages), 6),
        "source_s": round(statistics.median(s["source_s"] for s in stages), 6),
        "assemble_solve_s": round(statistics.median(s["assemble_solve_s"] for s in stages), 6),
        "peak_rss_mb": peak_rss_mb,
        "current_rss_mb": cur_rss_mb,
        "baseline_median_s": base_med,
        "median_delta_pct": med_delta_pct,
        "median_flag_gt_10pct": med_flag,
        "baseline_rss_mb": base_rss,
        "rss_delta_pct": rss_delta_pct,
        "rss_flag_gt_10pct": rss_flag,
        "converged": bool(all_converged),
        "status": status,
        "notes": "; ".join(notes_parts),
    }


def _run_memory_budget_checks(board_path: Path) -> list[dict[str, Any]]:
    """Verify pre-run MemoryBudgetExceededError and low_precision_opt_in downscaling."""
    records: list[dict[str, Any]] = []

    rss_before, _ = _process_tree_rss_mb()
    t0 = time.perf_counter()
    rejected = False
    est_mb = 0.0
    budget_mb = 64.0
    try:
        solve_board_voxel_3d_thermal(
            board_path,
            nx=2000,
            ny=2000,
            memory_budget_mb=budget_mb,
            low_precision_opt_in=False,
            demo_synthetic=True,
        )
    except MemoryBudgetExceededError as exc:
        rejected = True
        est_mb = round(exc.estimated_bytes / (1024.0 * 1024.0), 2)
    elapsed_rej = round(time.perf_counter() - t0, 6)
    rss_after, peak_after = _process_tree_rss_mb()
    records.append(
        {
            "board": board_path.name,
            "op": "memory_budget_reject_2000x2000",
            "kind": "memory_budget_guard",
            "runs": 1,
            "warmup": 0,
            "median_s": elapsed_rej,
            "min_s": elapsed_rej,
            "max_s": elapsed_rej,
            "mean_s": elapsed_rej,
            "serialize_median_s": 0.0,
            "parse_s": elapsed_rej,
            "mesh_s": 0.0,
            "source_s": 0.0,
            "assemble_solve_s": 0.0,
            "peak_rss_mb": peak_after,
            "current_rss_mb": rss_after,
            "baseline_median_s": None,
            "median_delta_pct": None,
            "median_flag_gt_10pct": False,
            "baseline_rss_mb": None,
            "rss_delta_pct": None,
            "rss_flag_gt_10pct": False,
            "converged": False,
            "status": "PASS" if (rejected and (rss_after - rss_before) < 64.0) else "FAIL",
            "notes": (
                f"rejected={rejected}, est_mb={est_mb}, budget_mb={budget_mb}, "
                f"rss_delta_mb={round(rss_after - rss_before, 3)}"
            ),
        }
    )

    t1 = time.perf_counter()
    res_opt = solve_board_voxel_3d_thermal(
        board_path,
        nx=200,
        ny=200,
        memory_budget_mb=8.0,
        low_precision_opt_in=True,
        demo_synthetic=True,
    )
    elapsed_opt = round(time.perf_counter() - t1, 6)
    rss_opt, peak_opt = _process_tree_rss_mb()
    req = res_opt["requested_params"]
    app = res_opt["applied_params"]
    downscaled = app["nx"] < req["nx"] and app["ny"] < req["ny"]
    warn_ok = "low_precision_opt_in_applied" in (res_opt.get("warnings") or [])
    conf_ok = res_opt["provenance"]["confidence_level"] == "screen_only"
    st_opt = _extract_stage_timings(res_opt, 0.0)
    records.append(
        {
            "board": board_path.name,
            "op": "low_precision_opt_in_200x200_8mb",
            "kind": "memory_budget_opt_in",
            "runs": 1,
            "warmup": 0,
            "median_s": elapsed_opt,
            "min_s": elapsed_opt,
            "max_s": elapsed_opt,
            "mean_s": elapsed_opt,
            "serialize_median_s": 0.0,
            "parse_s": st_opt["parse_s"],
            "mesh_s": st_opt["mesh_s"],
            "source_s": st_opt["source_s"],
            "assemble_solve_s": st_opt["assemble_solve_s"],
            "peak_rss_mb": peak_opt,
            "current_rss_mb": rss_opt,
            "baseline_median_s": None,
            "median_delta_pct": None,
            "median_flag_gt_10pct": False,
            "baseline_rss_mb": None,
            "rss_delta_pct": None,
            "rss_flag_gt_10pct": False,
            "converged": bool(res_opt["converged"]),
            "status": "PASS" if (downscaled and warn_ok and conf_ok and res_opt["converged"]) else "FAIL",
            "notes": (
                f"requested={req['nx']}x{req['ny']}, applied={app['nx']}x{app['ny']}, "
                f"confidence={res_opt['provenance']['confidence_level']}"
            ),
        }
    )
    return records


def _load_baseline_map(baseline_json: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    if baseline_json is None or not baseline_json.is_file():
        return {}
    raw = json.loads(baseline_json.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        return {}
    mapping: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in raw:
        if isinstance(entry, dict) and entry.get("board") and entry.get("op"):
            mapping[(str(entry["board"]), str(entry["op"]))] = entry
    return mapping


def _build_default_tasks(
    base_map: dict[tuple[str, str], dict[str, Any]],
    *,
    warmup: int,
    runs: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    b_mini2 = DEFAULT_PUBLIC_BOARDS["mini_2layer.epro2"]
    b_mini4 = DEFAULT_PUBLIC_BOARDS["mini_4layer.eprj3"]
    b_dap = DEFAULT_PUBLIC_BOARDS["daplink_sanitized.epro2"]

    rows.append(_run_cold_start_subprocess(b_mini2, nx=16, ny=16))
    rows.append(_run_cold_start_subprocess(b_dap, nx=16, ny=16))

    # mini_2layer.epro2 suite
    rows.append(
        _benchmark_operation(
            "mini_2layer.epro2",
            "steady_16x16",
            lambda: solve_board_voxel_3d_thermal(b_mini2, nx=16, ny=16, demo_synthetic=True),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("mini_2layer.epro2", "steady_16x16")),
        )
    )
    rows.append(
        _benchmark_operation(
            "mini_2layer.epro2",
            "transient_16x16",
            lambda: solve_board_voxel_3d_transient(
                b_mini2, nx=16, ny=16, n_steps=12, t_end_s=12.0, component_powers_w={"L1": 1.5}
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "mini_2layer.epro2",
            "dc_ir_16x16",
            lambda: solve_board_voxel_3d_dc_ir(
                b_mini2, nx=16, ny=16, current_a=2.0, allow_auto_ports=True
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "mini_2layer.epro2",
            "electrothermal_16x16",
            lambda: solve_board_voxel_3d_electrothermal(
                b_mini2,
                nx=16,
                ny=16,
                current_a=2.0,
                component_powers_w={"L1": 1.0},
                allow_auto_ports=True,
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "mini_2layer.epro2",
            "bundle_12x12",
            lambda: run_board_3d_multiphysics_bundle(
                b_mini2, nx=12, ny=12, n_steps=12, demo_synthetic=True
            ),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("mini_2layer.epro2", "bundle_12x12")),
        )
    )

    # mini_4layer.eprj3 suite
    rows.append(
        _benchmark_operation(
            "mini_4layer.eprj3",
            "steady_16x16",
            lambda: solve_board_voxel_3d_thermal(b_mini4, nx=16, ny=16, demo_synthetic=True),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("mini_4layer.eprj3", "steady_16x16")),
        )
    )
    rows.append(
        _benchmark_operation(
            "mini_4layer.eprj3",
            "bundle_12x12",
            lambda: run_board_3d_multiphysics_bundle(
                b_mini4, nx=12, ny=12, n_steps=12, demo_synthetic=True
            ),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("mini_4layer.eprj3", "bundle_12x12")),
        )
    )

    # daplink_sanitized.epro2 suite
    rows.append(
        _benchmark_operation(
            "daplink_sanitized.epro2",
            "steady_16x16",
            lambda: solve_board_voxel_3d_thermal(b_dap, nx=16, ny=16, demo_synthetic=True),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("daplink_sanitized.epro2", "steady_16x16")),
        )
    )
    rows.append(
        _benchmark_operation(
            "daplink_sanitized.epro2",
            "transient_16x16",
            lambda: solve_board_voxel_3d_transient(
                b_dap,
                nx=16,
                ny=16,
                n_steps=12,
                t_end_s=12.0,
                component_powers_w={"U1": 1.2, "U2": 0.8},
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "daplink_sanitized.epro2",
            "dc_ir_16x16",
            lambda: solve_board_voxel_3d_dc_ir(
                b_dap,
                nx=16,
                ny=16,
                current_a=2.0,
                ports=DAPLINK_3V3_PORTS,
                allow_auto_ports=False,
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "daplink_sanitized.epro2",
            "electrothermal_16x16",
            lambda: solve_board_voxel_3d_electrothermal(
                b_dap,
                nx=16,
                ny=16,
                current_a=2.0,
                component_powers_w={"U1": 1.2},
                ports=DAPLINK_3V3_PORTS,
                allow_auto_ports=False,
            ),
            warmup=warmup,
            runs=runs,
        )
    )
    rows.append(
        _benchmark_operation(
            "daplink_sanitized.epro2",
            "bundle_12x12",
            lambda: run_board_3d_multiphysics_bundle(
                b_dap, nx=12, ny=12, n_steps=12, demo_synthetic=True
            ),
            warmup=warmup,
            runs=runs,
            baseline_entry=base_map.get(("daplink_sanitized.epro2", "bundle_12x12")),
        )
    )

    rows.extend(_run_memory_budget_checks(b_dap))
    return rows


def _benchmark_extra_board(board_path: Path, *, runs: int) -> list[dict[str, Any]]:
    """Benchmark an extra user-supplied real board (e.g. KiCad PCB) across workflows."""
    label = f"{board_path.parent.name}/{board_path.name}"
    out: list[dict[str, Any]] = []
    out.append(
        _benchmark_operation(
            label,
            "steady_16x16_demo",
            lambda: solve_board_voxel_3d_thermal(board_path, nx=16, ny=16, demo_synthetic=True),
            warmup=1,
            runs=max(1, runs),
        )
    )
    out.append(
        _benchmark_operation(
            label,
            "transient_16x16_demo",
            lambda: solve_board_voxel_3d_transient(
                board_path, nx=16, ny=16, n_steps=6, t_end_s=6.0, demo_synthetic=True
            ),
            warmup=0,
            runs=max(1, runs),
        )
    )
    try:
        out.append(
            _benchmark_operation(
                label,
                "dc_ir_16x16_auto",
                lambda: solve_board_voxel_3d_dc_ir(
                    board_path, nx=16, ny=16, current_a=2.0, allow_auto_ports=True
                ),
                warmup=0,
                runs=max(1, runs),
            )
        )
    except InputValidationError as exc:
        cur_rss, peak_rss = _process_tree_rss_mb()
        out.append(
            {
                "board": label,
                "op": "dc_ir_16x16_auto",
                "kind": "warm_timed",
                "runs": 0,
                "warmup": 0,
                "median_s": 0.0,
                "min_s": 0.0,
                "max_s": 0.0,
                "mean_s": 0.0,
                "serialize_median_s": 0.0,
                "parse_s": 0.0,
                "mesh_s": 0.0,
                "source_s": 0.0,
                "assemble_solve_s": 0.0,
                "peak_rss_mb": peak_rss,
                "current_rss_mb": cur_rss,
                "baseline_median_s": None,
                "median_delta_pct": None,
                "median_flag_gt_10pct": False,
                "baseline_rss_mb": None,
                "rss_delta_pct": None,
                "rss_flag_gt_10pct": False,
                "converged": False,
                "status": "SKIPPED",
                "notes": f"{exc.error_code}: {exc}",
            }
        )
    return out


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDNAMES, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in CSV_FIELDNAMES})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline-json",
        type=Path,
        default=None,
        help="Optional baseline JSON file for median_s / rss_mb delta comparison.",
    )
    parser.add_argument(
        "--out-csv",
        type=Path,
        default=None,
        help="Optional CSV output path.",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=None,
        help="Optional JSON output path.",
    )
    parser.add_argument("--warmup", type=int, default=1, help="Warmup iterations per benchmark.")
    parser.add_argument("--runs", type=int, default=5, help="Timed iterations per benchmark.")
    parser.add_argument(
        "--extra-board",
        type=Path,
        action="append",
        default=[],
        help="Optional extra PCB file(s) to benchmark in addition to public fixtures.",
    )
    parser.add_argument(
        "--extra-runs",
        type=int,
        default=2,
        help="Timed iterations for each --extra-board.",
    )
    args = parser.parse_args(argv)

    base_map = _load_baseline_map(args.baseline_json)
    rows = _build_default_tasks(base_map, warmup=args.warmup, runs=args.runs)
    for extra in args.extra_board:
        if extra.exists():
            rows.extend(_benchmark_extra_board(extra, runs=args.extra_runs))

    flagged_gt_10pct = [
        {"board": r["board"], "op": r["op"], "median_delta_pct": r["median_delta_pct"], "rss_delta_pct": r["rss_delta_pct"]}
        for r in rows
        if r["median_flag_gt_10pct"] or r["rss_flag_gt_10pct"]
    ]

    summary = {
        "thread_env": {
            "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
            "OPENBLAS_NUM_THREADS": os.environ.get("OPENBLAS_NUM_THREADS"),
            "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS"),
            "NUMEXPR_NUM_THREADS": os.environ.get("NUMEXPR_NUM_THREADS"),
        },
        "python_version": sys.version.split()[0],
        "baseline_json": None if args.baseline_json is None else str(args.baseline_json),
        "total_benchmarks": len(rows),
        "passed": sum(1 for r in rows if r["status"] == "PASS"),
        "failed": sum(1 for r in rows if r["status"] == "FAIL"),
        "skipped": sum(1 for r in rows if r["status"] == "SKIPPED"),
        "flagged_gt_10pct": flagged_gt_10pct,
        "rows": rows,
    }

    if args.out_csv is not None:
        _write_csv(args.out_csv, rows)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(summary, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
