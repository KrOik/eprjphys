"""Progress for ordered stitching stages. No tracker is required for CLI calls."""

from eprjphys.core.progressive import StageSpec, current_progressive_tracker
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

_LABELS = {
    "init": ("建立铜层索引", 2),
    "vias": ("检查换层回流", 4),
    "pours": ("检查铺铜覆盖", 10),
    "pad": ("焊盘扇出", 5),
    "loads": ("计算载流热点", 10),
    "power": ("电源缝合", 10),
    "return": ("换层回流", 6),
    "ground": ("地缝合", 6),
    "physics": ("评估物理收益", 10),
    "finish": ("整理结果", 1),
}


def stitch_stages(action, steps=(), physics=False, hotspots=False, coverage_scope="all"):
    keys = ["init"]
    if action == "coverage":
        if coverage_scope != "pour":
            keys.append("vias")
        if coverage_scope != "return":
            keys.append("pours")
    else:
        if isinstance(steps, str):
            steps = [x.strip() for x in steps.split(",")]
        for step in ("pad", "power", "return", "ground"):
            if step not in steps:
                continue
            if step == "power" and (physics or hotspots):
                keys.append("loads")
            if action != "evaluate":
                keys.append(step)
        if physics:
            keys.append("physics")
    keys.append("finish")
    return [
        StageSpec("stitch_" + k, _LABELS[k][0], _LABELS[k][1], 1000 * _LABELS[k][1]) for k in keys
    ]


def advance(step, detail="", done=0, total=0, *, fraction=None):
    check_solver_cancelled()
    tracker = current_progressive_tracker()
    if tracker is None or not tracker.has_stage("stitch_" + step):
        return
    tracker.update_subprogress(
        "stitch_" + step,
        fraction if fraction is not None else done / max(total, 1),
        detail,
        done_units=done if total else None,
        total_units=total or None,
    )


def complete(step):
    check_solver_cancelled()
    tracker = current_progressive_tracker()
    if tracker is not None and tracker.has_stage("stitch_" + step):
        tracker.finish_stage("stitch_" + step)
