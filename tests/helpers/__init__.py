"""Shared test helpers for board builders, HTTP bridge harnesses, and gate assertions."""

from __future__ import annotations

from helpers.board_builders import (
    four_layer_stackup,
    make_board,
    make_component_body,
    make_topology_part,
    make_topology_pins,
    rect,
    rotated_rect,
    two_layer_stackup,
)
from helpers.bridge_harness import http_json, running_bridge
from helpers.gate_assertions import (
    DEFAULT_FORBIDDEN_SOLVER_IMPORTS,
    assert_no_forbidden_imports,
    finding_code_set,
    finding_codes,
    findings_for_code,
)

__all__ = [
    "DEFAULT_FORBIDDEN_SOLVER_IMPORTS",
    "assert_no_forbidden_imports",
    "finding_code_set",
    "finding_codes",
    "findings_for_code",
    "four_layer_stackup",
    "http_json",
    "make_board",
    "make_component_body",
    "make_topology_part",
    "make_topology_pins",
    "rect",
    "rotated_rect",
    "running_bridge",
    "two_layer_stackup",
]
