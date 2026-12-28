"""Optional nested hybrid-trace DC solve; the default centre graph stays untouched."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter
from typing import TYPE_CHECKING

import numpy as np

from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.dc_types import ContactCalibration, CoupledRoiConfig, DcIr25DResult
from eprjphys.solvers.parallel_linalg import ParallelSpdSolver
from eprjphys.solvers.roi_fields import recover_result
from eprjphys.solvers.roi_mesh import CopperGrid, build_traces
from eprjphys.solvers.roi_network import Network
from eprjphys.solvers.roi_schur import CoarseSolve, choose_patches, solve_patches

if TYPE_CHECKING:
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel


@contextmanager
def _stage(event: str, nodes: int) -> Iterator[None]:
    """Only constant stage names and bucketed sizes leave the numerics."""
    collector = get_active_timing_collector()
    span = collector.start_span(event) if collector else None
    start = perf_counter()
    failed = True
    try:
        yield
        failed = False
    finally:
        elapsed = span.end(failed=failed) if span else (perf_counter() - start) * 1e3
        get_telemetry_tracker().track(
            event,
            surface="solver",
            duration_ms=elapsed,
            properties={"nodes_bucket": bucket_count(nodes)},
            status="error" if failed else "ok",
            error_code="DC_STAGE_FAILED" if failed else None,
        )


class AdaptiveDC:
    """Reuse geometry and the initially marked set; reassemble all materials every solve."""

    def __init__(
        self,
        model: CachedDCIRModel,
        config: CoupledRoiConfig | None,
        calibration: ContactCalibration | None,
    ):
        self.config = config
        self.calibration = calibration
        if model.mesh.dc_u is None and model.conductance_scale is not None:
            scale = model.conductance_scale[model.active_mask]
            if not np.allclose(scale, 1.0):
                raise ValueError("Width-scaled masks lack polygon openings. Use cut cells.")
        with _stage("solver.dc_trace_mesh", model.n_copper):
            traces = build_traces(CopperGrid.coarse(model))
        if calibration:
            with _stage("solver.dc_contact_calibration", model.n_copper):
                self.coarse = Network(model, traces, calibration)
        else:
            self.coarse = Network(model, traces, None)
        self.selection = None
        # One immutable trace topology, new numeric stamps at each temperature.
        self._coarse_solver = ParallelSpdSolver(track_stage=False)

    def solve(
        self,
        model: CachedDCIRModel,
        temp_field: np.ndarray,
        top_n: int | None,
    ) -> DcIr25DResult:
        temp = model.mesh.node_temperatures(temp_field)
        _, sigma = model.mesh._sigma_nodes(temp_field)
        sheet = sigma * model.thicknesses_m[model.copper_coords[:, 0]]
        stage = (
            "solver.dc_trace_spd" if CoarseSolve.uses_cache(self.coarse) else "solver.dc_trace_lu"
        )
        with _stage(stage, self.coarse.n_dofs):
            base = CoarseSolve(self.coarse.evaluate(temp, sheet), cache=self._coarse_solver)
        reason = None
        patches, probes, indicators = [], 0, ()
        if self.config is not None:
            auto = self.config.rois is None
            reason = "dual_flux" if auto else "explicit"
            if self.selection is None:
                event = "solver.roi_dual_flux" if auto else "solver.roi_explicit"
                with _stage(event, self.coarse.n):
                    self.selection = choose_patches(model, base, self.config, temp, sheet)
            patches, probes, indicators = self.selection
            with _stage("solver.roi_schur", sum(len(p.interface) for p in patches)):
                updated, states, residual = solve_patches(base, patches, temp, sheet)
        else:
            updated, states, residual = base.voltage, [], 0.0
        return recover_result(
            model,
            base,
            states,
            updated,
            residual,
            temp,
            model.default_top_n_hotspots if top_n is None else top_n,
            reason,
            probes,
            indicators,
        )
