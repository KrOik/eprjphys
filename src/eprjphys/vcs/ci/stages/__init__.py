"""One module per CI stage; each exposes `run(ctx, stage)`."""

from eprjphys.vcs.ci.stages import (
    bom_netlist,
    constraints,
    integrity,
    native_drc,
    netcheck,
    physics,
    semantic_diff,
)

__all__ = [
    "bom_netlist",
    "constraints",
    "integrity",
    "native_drc",
    "netcheck",
    "physics",
    "semantic_diff",
]
