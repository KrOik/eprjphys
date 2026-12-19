"""Stages for standalone geometry checks, also cancellable in longer jobs."""

from eprjphys.core.progressive import StageSpec

from .progressive_hooks import check_solver_cancelled, study_progress


def gate_stages(gate):
    routing = "检查走线净距" if gate == "padcheck" else "检查铜皮连通与制造规则"
    return [
        StageSpec("gate_model", "提取铜形与焊盘", 2, 1100),
        StageSpec("gate_clearance", "检查净距与重叠", 3, 2000),
        StageSpec("gate_outline", "检查板框与开槽", 1, 900),
        StageSpec("gate_routing", routing, 4, 2300),
        StageSpec("gate_results", "整理检查结果", 1, 500),
    ]


def gate_step(previous, current):
    study_progress("gate_" + previous, finish=True)
    study_progress("gate_" + current)


def checked(rows):
    for i, row in enumerate(rows):
        if i % 64 == 0:
            check_solver_cancelled()
        yield row
