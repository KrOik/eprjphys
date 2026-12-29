"""Shared solver model builders and cache-isolation helpers for physics tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.server import thermal_study
from eprjphys.solvers import BoardDiscretization, CachedDCIRModel, TerminalSpec
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
)


def dc_model(board: BoardGeometry, space: BoardDiscretization) -> CachedDCIRModel:
    """Build a standard 2-terminal cached DC IR model for ``board_case()``."""
    return CachedDCIRModel.from_board(
        board,
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=3.3)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        discretization=space,
    )


def scan_config() -> GndReturnScanConfig:
    """Build a standard 5-point GND return-path noise scan configuration for ``board_case()``."""
    return GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=1,
        reference_point=("Top", 1.5, 3.5),
        n_points=5,
        aggressors=[NoiseAggressorSpec("a", "a", "custom", "Bot", 14.5, 3.5, associated_net="CLK")],
        victims=[NoiseVictimSpec("b", "b", "custom", "Top", 12.5, 3.5)],
        decaps=[DecapElement("C1", "VCC", "GND", "Bot", 13.5, 3.5, 1e-7, 0.6e-9, 0.01)],
    )


def isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Isolate ``EPRJPHYS_HOME`` and telemetry state inside ``tmp_path``."""
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def clear_thermal_cache() -> Iterator[None]:
    """Clear thermal study caches before and after a test."""
    thermal_study.clear_thermal_study_cache()
    yield
    thermal_study.clear_thermal_study_cache()
