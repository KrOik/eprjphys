"""Static, geometry-free span labels for broadband solver stages."""

from contextlib import contextmanager

from eprjphys.core.observability import TimingCollector, get_active_timing_collector
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker


@contextmanager
def frequency_stage(name, size):
    """Emit only a fixed action, bucketed work size, duration and outcome."""
    collector = get_active_timing_collector() or TimingCollector("frequency", "solver")
    span = collector.start_span(name)
    failed = True
    try:
        yield
        failed = False
    finally:
        duration = span.end(failed=failed)
        get_telemetry_tracker().track(
            "solver." + name,
            surface="solver",
            properties={"samples_bucket": bucket_count(size)},
            duration_ms=duration,
            status="error" if failed else "ok",
            error_code="SOLVE_FAILED" if failed else None,
        )
