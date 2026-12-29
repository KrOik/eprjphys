"""Compare the same load case and the same image ports before/after each stage."""

from collections import defaultdict
from dataclasses import dataclass

from eprjphys.core.intent import PowerIntent
from eprjphys.patching.models import AdditivePatch
from eprjphys.solvers.gnd_decap_helpers import auto_detect_decaps
from eprjphys.solvers.gnd_return import evaluate_crossings
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    ReturnPathIssueKind,
    is_high_speed_net,
)


@dataclass(frozen=True)
class PowerBaseline:
    """Retain the exact load case and comparison metrics, not full solver grids."""

    inputs: dict
    drop_mv: float
    utilization: float
    hotspots: tuple
    assessments: tuple

    @classmethod
    def from_case(cls, case):
        inputs = {
            key: getattr(case, key)
            for key in (
                "source_refs",
                "sink_refs",
                "current_a",
                "voltage_v",
                "sink_currents",
                "sink_weights",
            )
        }
        return cls(
            inputs,
            case.ir_result.max_ir_drop_v * 1e3,
            case.via_report.max_utilization,
            tuple(case.ir_result.hotspots),
            tuple(case.via_report.assessments),
        )


@dataclass(frozen=True)
class StitchPreview:
    grounds: set[str]
    power_nets: list[str]
    batches: tuple[tuple[str, list[AdditivePatch]], ...]
    baselines: dict[str, PowerBaseline]
    errors: dict[str, str] | None
    intent: PowerIntent | None


def compare_mounting(before, after, patches, grounds):
    layers = [layer_name.name for layer_name in before.copper_layers()]
    refs = {p.params["refdes"] for p in patches}

    def detect(board):
        check_solver_cancelled()
        if not refs:
            return {}
        return {
            c.refdes: c.mounting_esl_h * 1e9
            for n in sorted(grounds)
            for c in auto_detect_decaps(board, n, layers)
            if c.refdes in refs and c.power_contact and c.ground_contact
        }

    a, b = detect(before), detect(after)
    rows = [
        dict(refdes=r, before_nh=a[r], after_nh=b[r], saved_nh=a[r] - b[r])
        for r in sorted(a.keys() & b.keys())
    ]
    return dict(
        capacitors=rows,
        delta_l_mount_nh=sum(r["saved_nh"] for r in rows) if rows else None,
        missing_contacts=sorted(a.keys() ^ b.keys()),
    )


def compare_returns(before, patches):
    grouped, results = defaultdict(list), []

    def priority(p):
        return not is_high_speed_net(p.params["signal_net"], before), p.patch_id

    for patch in sorted(patches, key=priority)[:12]:
        p = patch.params
        refs = p["reference_layers"]
        if len(refs) < 2:
            results.append(
                dict(
                    patch_id=patch.patch_id, status="geometry_only", reason="single_reference_layer"
                )
            )
            continue
        xy = tuple(p["signal_xy_mm"])
        layers = p["signal_layers"]
        c = BoardReturnPathCrossing(
            p["signal_net"],
            f"{layers[0]}->{layers[-1]}",
            refs[0],
            ReturnPathIssueKind.LAYER_TRANSITION,
            xy,
            xy,
            0.0,
            p["signal_pad_mm"],
            1.0,
            (p["x_mm"], p["y_mm"]),
            patch.net,
            tuple(refs),
            end_ref_layer=refs[-1],
            candidate_drill_mm=p["drill_mm"],
            candidate_pad_mm=p["pad_mm"],
        )
        grouped[patch.net].append((patch.patch_id, c))
    for net, items in grouped.items():
        check_solver_cancelled()
        ids, crossings = zip(*items, strict=True)
        values = evaluate_crossings(before, crossings, 100e6, gnd=net)
        results.extend(dict(patch_id=k, **v) for k, v in zip(ids, values, strict=True))
    return results
