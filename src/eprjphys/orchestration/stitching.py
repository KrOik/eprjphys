"""Stitching coverage audit and via remedy planning."""

from __future__ import annotations

import dataclasses
import math
from copy import deepcopy
from pathlib import Path

import numpy as np

from eprjphys.adapters.lceda_cli import LcedaCliAdapter
from eprjphys.core.intent import load_power_intent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import dumps_canonical, quantize_float
from eprjphys.orchestration.analysis import run_board_analysis
from eprjphys.orchestration.board_cache import _ensure_board, invalidate_board_cache
from eprjphys.orchestration.common import _seal_pipeline_dict
from eprjphys.solvers.stitch_progress import advance as stitch_advance
from eprjphys.solvers.stitch_progress import complete as stitch_complete
from eprjphys.solvers.worker_runner import SolverWorkerError


def _stitch_metrics(board, surface, event, started, steps=()):
    from time import perf_counter

    from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
    from eprjphys.patching.stitch_planner import STEPS

    fields = dict(
        layers_bucket=bucket_count(len(board.copper_layers())),
        vias_bucket=bucket_count(len(board.vias)),
        steps_mask=sum(1 << i for i, s in enumerate(STEPS) if s in steps),
    )
    get_telemetry_tracker().track(
        event,
        surface=surface,
        status="ok",
        properties=fields,
        duration_ms=(perf_counter() - started) * 1000,
    )
    return fields


def _stitch_outputs(board_or_path, out_json, out_html=None):
    paths = [Path(p).resolve() for p in (out_json, out_html) if p]
    if len(set(paths)) != len(paths) or (
        not isinstance(board_or_path, BoardGeometry) and Path(board_or_path).resolve() in paths
    ):
        raise ValueError("Output files must be distinct from the input and each other")


def _stitch_payload(result, surface, out_json, pretty):
    payload = _seal_pipeline_dict(result, surface)
    if out_json:
        path = Path(out_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            dumps_canonical(payload, pretty=pretty) + "\n", encoding="utf-8", newline="\n"
        )
    return payload


def run_signal_coverage(
    board_or_path,
    *,
    scope="all_non_ground",
    ground_nets=None,
    nets=None,
    pixel_mm=0.1,
    ground_mm=3.0,
    power_mm=10.0,
    target_distance_mm=1.5,
    f_max_mhz=None,
    rise_time_ns=None,
    include_fields=False,
    store_map=None,
    coverage_scope="all",
    out_html=None,
    out_json=None,
    pretty=False,
    surface="cli",
):
    """Audit physical layer contacts and separate unreachable from repairable copper."""
    from time import perf_counter

    from eprjphys.report.html_report import encode_stitch_maps, render_stitch_report
    from eprjphys.solvers.stitch_coverage import (
        CopperScene,
        ReturnAudit,
        ground_radius_mm,
        iter_pour_batches,
        measure_board_return_vias,
    )

    _stitch_outputs(board_or_path, out_json, out_html)
    started = perf_counter()
    board = _ensure_board(board_or_path)
    stitch_advance("init", "读取铺铜和过孔")
    scene = CopperScene(board, pixel_mm, ground_nets)
    stitch_complete("init")
    if coverage_scope not in ("all", "return", "pour"):
        raise ValueError("Unknown coverage scope")
    include_maps = include_fields or bool(out_html)
    audit = ReturnAudit(scene, [], {}, target_distance_mm)
    if coverage_scope != "pour":
        stitch_advance("vias", "计算参考层距离")
        audit = measure_board_return_vias(
            board,
            scene=scene,
            scope=scope,
            nets=nets,
            target_distance_mm=target_distance_mm,
            include_fields=include_maps,
        )
        stitch_complete("vias")
    radius = ground_radius_mm(board, f_max_mhz, rise_time_ns, ground_mm=ground_mm)
    px = scene.grid.pixel_mm
    selected = [n for n in scene.multilayer if nets is None or n in nets]
    store = None if out_html else store_map
    maps = encode_stitch_maps(audit, [], store=store) if include_maps else []
    audit.fields.clear()
    entries = []
    if coverage_scope != "return":
        for batch in iter_pour_batches(scene, selected, ground_mm=radius, power_mm=power_mm):
            encoded = encode_stitch_maps(audit, batch, store=store) if include_maps else []
            for index, f in enumerate(batch):
                area = float(np.count_nonzero(f.fill_mask)) * px**2
                uncovered = f.uncovered_mm2
                blocked = f.unstitchable_mm2
                fixable = area - blocked
                layer = dict(
                    net=f.net,
                    layer=f.layer,
                    target_mm=f.target_mm,
                    copper_mm2=round(area, 6),
                    uncovered_mm2=round(uncovered, 6),
                    unstitchable_mm2=round(blocked, 6),
                    coverage_ratio=round(1 - uncovered / fixable, 6) if fixable > 1e-9 else None,
                )
                entries.append((layer, uncovered, blocked, encoded[index] if encoded else None))
        stitch_complete("pours")
    entries.sort(key=lambda item: (-item[0]["uncovered_mm2"], item[0]["net"], item[0]["layer"]))
    stitch_advance("finish", "整理过孔和图层")
    rows = []
    for t in audit.targets:
        v = t.via
        ends = [
            dict(
                layer=e.layer,
                ref_layer=e.ref_layer,
                ground_net=e.ground_net,
                distance_mm=quantize_float(e.distance_mm, 4),
                served=e.served,
                status="OUTSIDE_GROUND"
                if not e.ref_layer
                else "UNREACHABLE"
                if not math.isfinite(e.distance_mm)
                else "SERVED"
                if e.served
                else "TOO_FAR",
            )
            for e in t.ends
        ]
        rows.append(
            dict(
                net=v.net,
                x_mm=round(v.x_mm, 6),
                y_mm=round(v.y_mm, 6),
                is_tht_pad=v.is_tht_pad,
                connected_layers=list(t.connected_layers),
                exempt=t.exempt,
                served=t.served,
                ends=ends,
                distance_mm=None if t.exempt else quantize_float(t.distance_mm, 4),
            )
        )
    result = dict(
        ok=True,
        board=board.name,
        scope=scope,
        coverage_scope=coverage_scope,
        ground_nets=sorted(scene.grounds),
        warnings=scene.warnings,
        ground_mm=radius,
        power_mm=power_mm,
        pixel_mm=px,
        target_distance_mm=target_distance_mm,
        targets=rows,
        unserved_indices=[
            i for i, row in enumerate(rows) if not row["exempt"] and not row["served"]
        ],
        served_count=len(rows) - audit.exempt_count - len(audit.unserved),
        exempt_count=audit.exempt_count,
        unserved_count=len(audit.unserved),
        layers=[item[0] for item in entries],
        uncovered_mm2=round(sum(item[1] for item in entries), 6),
        unstitchable_mm2=round(sum(item[2] for item in entries), 6),
    )
    if include_fields or out_html:
        result["maps"] = maps + [item[3] for item in entries]
        result["holes"] = [[v.net, v.x_mm, v.y_mm, v.pad_mm] for v in scene.holes]
        if out_html:
            path = Path(out_html)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render_stitch_report(result), encoding="utf-8")
            result["out_html"] = str(path)
        if not include_fields:
            result.pop("maps")
            result.pop("holes")
    _stitch_metrics(board, "solver", "solver.stitch_coverage", started)
    return _stitch_payload(result, surface, out_json, pretty)


def run_remedy_stitch(
    board_or_path,
    *,
    pcb_index=None,
    steps=("pad", "power", "return", "ground"),
    with_physics=False,
    power_scope="all",
    use_hotspots=False,
    capture_preview=None,
    review_preview=None,
    apply=False,
    adapter=None,
    intent=None,
    intent_path=None,
    out_json=None,
    out_html=None,
    pretty=False,
    surface="cli",
    **options,
):
    """Cascade virtual changes. Native edits are restricted to explicit LC EDA writes."""
    from time import perf_counter

    from eprjphys.core.net_classification import is_power_or_supply_net
    from eprjphys.patching.stitch_physics import (
        PowerBaseline,
        StitchPreview,
        compare_mounting,
        compare_returns,
    )
    from eprjphys.patching.stitch_planner import (
        StitchPlan,
        append_stitch_batch,
        plan_four_step_stitch,
    )
    from eprjphys.solvers.stitch_coverage import CopperScene, ground_radius_mm

    started = perf_counter()
    _stitch_outputs(board_or_path, out_json, out_html)
    board = _ensure_board(board_or_path, pcb_index=pcb_index)
    if intent_path:
        intent = load_power_intent(Path(intent_path))
    stitch_advance("init", "读取铺铜和过孔")
    if review_preview is not None:
        if apply or not with_physics:
            raise ValueError("Review is read-only")
        grounds = review_preview.grounds
        power_nets = review_preview.power_nets
        batches = review_preview.batches
        plan = StitchPlan(board=board)
        for step, patches in batches:
            before = plan.board
            plan.board = append_stitch_batch(before, patches)
            plan.stages[step] = (before, plan.board, patches)
    else:
        scene = CopperScene(board, options.get("pixel_mm", 0.1), options.get("ground_nets"))
        grounds = scene.grounds
        if power_scope not in ("all", "power"):
            raise ValueError("Unknown power scope")
        named = options.get("nets")
        power_nets = [
            n
            for n in scene.multilayer
            if n not in grounds
            and (
                n in named
                if named is not None
                else (
                    power_scope == "all"
                    or is_power_or_supply_net(n)
                    or (board.nets.get(n) and board.nets[n].is_power)
                    or (intent and intent.get_rail(n))
                )
            )
        ]
    stitch_complete("init")
    physics = {}
    loads = {}

    def solve_power(power_board):
        errors = {}
        for index, net in enumerate(power_nets):
            stitch_advance(
                "loads", f"{net} · 基线 {index + 1}/{len(power_nets)}", index, len(power_nets)
            )
            try:
                case = run_board_analysis(
                    power_board, net=net, intent=intent, skip_return_path=True, top_n=50
                )
                if case.ir_result.skipped_sinks:
                    errors[net] = "disconnected_sinks"
                else:
                    loads[net] = PowerBaseline.from_case(case)
                del case
            except SolverWorkerError:
                raise
            except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
                errors[net] = str(exc)
        stitch_complete("loads")
        physics["power_unavailable"] = errors
        return loads, loads

    if review_preview is None:
        plan = plan_four_step_stitch(
            board,
            scene=scene,
            steps=steps,
            power_nets=power_nets,
            before_power=(lambda stage: solve_power(stage.board))
            if with_physics or use_hotspots
            else None,
            **options,
        )
        if capture_preview:
            capture_preview(
                StitchPreview(
                    grounds,
                    power_nets,
                    tuple((k, stage[2]) for k, stage in plan.stages.items()),
                    loads,
                    physics.get("power_unavailable"),
                    deepcopy(intent) if loads else None,
                )
            )
    elif "power" in plan.stages:
        if review_preview.baselines and review_preview.intent == intent:
            loads = review_preview.baselines
            physics["power_unavailable"] = dict(review_preview.errors or {})
            stitch_complete("loads")
        else:
            solve_power(plan.stages["power"][0])
    counts = {k: len(stage[2]) for k, stage in plan.stages.items()}
    if with_physics:
        stitch_advance("physics", "检查去耦电容安装电感")
        if "pad" in counts:
            physics.update(compare_mounting(*plan.stages["pad"], grounds))
        if "power" in counts:
            physics["power"] = []
            for index, (net, old) in enumerate(loads.items()):
                stitch_advance(
                    "physics",
                    f"{net} · 改后 {index + 1}/{len(loads)}",
                    index,
                    len(loads),
                    fraction=(index + 1) / (len(loads) + 2),
                )
                try:
                    new = run_board_analysis(
                        plan.stages["power"][1],
                        net=net,
                        intent=intent,
                        **old.inputs,
                        skip_return_path=True,
                    )
                    if new.ir_result.skipped_sinks:
                        raise ValueError("disconnected_sinks")
                    a, b = old.drop_mv, new.ir_result.max_ir_drop_v * 1e3
                    u, w = old.utilization, new.via_report.max_utilization
                    physics["power"].append(
                        dict(
                            net=net,
                            current_a=old.inputs["current_a"],
                            before_drop_mv=a,
                            after_drop_mv=b,
                            delta_v_drop_mv=a - b,
                            before_utilization=u,
                            after_utilization=w,
                            delta_utilization=u - w,
                        )
                    )
                except SolverWorkerError:
                    raise
                except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
                    physics["power_unavailable"][net] = str(exc)
        if "return" in counts:
            stitch_advance("physics", "计算换层回路电感和转移阻抗", fraction=0.92)
            before, _, patches = plan.stages["return"]
            physics["return_ports"] = compare_returns(before, patches)
        physics["basis"] = "virtual_plan"
        physics["load_source"] = "intent" if intent else "auto_draft"
        stitch_complete("physics")
    stitch_advance("finish", "整理候选孔和阻塞点")
    if review_preview is not None:
        return _stitch_payload(
            dict(ok=True, dry_run=True, physics=physics), surface, out_json, pretty
        )
    result = dict(
        ok=True,
        board=board.name,
        dry_run=not apply,
        steps=counts,
        warnings=scene.warnings,
        power_nets=power_nets if "power" in counts else [],
        power_scope="selected" if options.get("nets") is not None else power_scope,
        hotspots=bool((with_physics or use_hotspots) and "power" in counts),
        effective_rules=plan.effective_rules,
        patch_count=len(plan.patches),
        patches=[dataclasses.asdict(p) for p in plan.patches],
        blocked=[dataclasses.asdict(s) for s in plan.blocked],
        ground_mm=ground_radius_mm(
            board,
            options.get("f_max_mhz"),
            options.get("rise_time_ns"),
            ground_mm=options.get("ground_mm", 3.0),
        ),
    )
    if with_physics:
        result["physics"] = physics
    if out_html:
        from eprjphys.report.html_report import render_stitch_report

        # Preserve the original fields as the background. This is always a
        # preview, even if a later native DRC round prunes some candidates.
        scan = run_signal_coverage(board, include_fields=True, surface=surface, **options)
        projected = run_signal_coverage(plan.board, surface=surface, **options)
        preview = {
            **result,
            "projected": {
                k: projected[k] for k in ("unserved_count", "uncovered_mm2", "unstitchable_mm2")
            },
        }
        path = Path(out_html)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_stitch_report(scan, preview=preview), encoding="utf-8")
        result["out_html"] = str(path)
    if apply:
        if not board.source_eda.lower().startswith(("jlc", "lceda")):
            raise ValueError("Native stitching requires an LC EDA board")
        if adapter is None:
            from eprjphys.adapters.lceda_cli import LcedaCliClient

            if isinstance(board_or_path, BoardGeometry):
                raise ValueError("Native writes require the source project")
            source = Path(board_or_path).resolve()
            root = source if source.is_dir() else source.parent
            if source.is_file() and source.suffix.lower() == ".epcb2":
                target = source
                if root.name.lower() == "pcb":
                    root = root.parent
            elif source.is_dir() or source.suffix.lower() == ".eprj3":
                from eprjphys.adapters.jlc_eprj3 import _is_jlc_zip_file
                from eprjphys.adapters.pcb_documents import pcb_documents

                if source.is_file() and _is_jlc_zip_file(source):
                    if len(pcb_documents(source)) > 1:
                        raise ValueError("Select one .epcb2 when applying in a multi-board project")
                    target = source
                elif pcb_index is not None:
                    docs = pcb_documents(root)
                    selected = docs[pcb_index - 1]
                    candidate = (root / selected.member).resolve() if selected.member else None
                    if (
                        candidate is None
                        or candidate.suffix.lower() != ".epcb2"
                        or not candidate.is_file()
                    ):
                        raise ValueError("Select one .epcb2 when applying in a multi-board project")
                    target = candidate
                else:
                    targets = sorted(root.rglob("*.epcb2"))
                    if len(targets) != 1:
                        raise ValueError("Select one .epcb2 when applying in a multi-board project")
                    target = targets[0]
            else:
                from eprjphys.adapters.pcb_documents import pcb_documents

                if len(pcb_documents(source)) > 1:
                    raise ValueError("Select one .epcb2 when applying in a multi-board project")
                target = source
            if target.suffix.lower() == ".epcb2" and (
                source.is_dir() or source.suffix.lower() != ".eprj3"
            ):
                indexes = sorted(root.glob("*.eprj3"))
                if len(indexes) == 1:
                    source = indexes[0]
            if target.suffix.lower() not in (".epcb2", ".epro2", ".eprj3") or not target.is_file():
                raise ValueError("Expected an LC EDA PCB or project file")
            native = LcedaCliAdapter(
                client=LcedaCliClient(timeout_s=150),
                project_path=source,
                epcb2_path=target,
                layer_id_to_name=board.layer_id_to_name,
            )
        else:
            native = adapter
        try:
            transaction = native.apply_batch_patches_with_prune(plan.patches)
        finally:
            if adapter is None:
                native.close()
            if not isinstance(board_or_path, BoardGeometry):
                invalidate_board_cache(board_or_path)
        result.update(
            transaction=transaction,
            applied=transaction["status"] == "applied",
            ok=transaction["status"] in ("applied", "no_changes"),
        )
    result["steps_mask"] = _stitch_metrics(board, "solver", "solver.stitch_plan", started, counts)[
        "steps_mask"
    ]
    return _stitch_payload(result, surface, out_json, pretty)
