"""Cross-track convergence tests for PowerIntent 0.2 projection and unified MLCC derating."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.capacitor_derating import resolve_capacitor_derating
from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.intent import (
    BoostSpec,
    BuckSpec,
    LoadGroupIntent,
    PowerIntent,
    PowerRailIntent,
    RegulatorIntent,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.solvers.gnd_return import _auto_detect_decaps
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets, power_flow


def _mini_board() -> BoardGeometry:
    return BoardGeometry(
        "convergence_demo",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 200e-6, permittivity=4.2),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6),
        ],
        components=[
            Component("J1", "connector", "Top Layer", 2.0, 5.0, value="12V_IN"),
            Component("U1", "ic", "Top Layer", 9.0, 5.0, value="BUCK_3V3"),
            Component("U2", "ic", "Top Layer", 18.0, 5.0, value="MCU"),
            Component(
                "C1",
                "capacitor",
                "Top Layer",
                14.0,
                5.0,
                footprint="0402",
                value="10uF 6.3V X5R",
            ),
        ],
        pads=[
            Pad("J1", "1", "VIN", "Top Layer", 2.0, 5.0, 1.0, 1.0),
            Pad("J1", "2", "GND", "Bottom Layer", 2.0, 7.0, 1.0, 1.0),
            Pad("U1", "1", "VIN", "Top Layer", 8.0, 5.0, 0.8, 0.8),
            Pad("U1", "2", "VDD", "Top Layer", 10.0, 5.0, 0.8, 0.8),
            Pad("U1", "3", "GND", "Bottom Layer", 9.0, 7.0, 0.8, 0.8),
            Pad("C1", "1", "VDD", "Top Layer", 14.0, 5.0, 0.5, 0.5),
            Pad("C1", "2", "GND", "Top Layer", 14.0, 6.2, 0.5, 0.5),
            Pad("U2", "1", "VDD", "Top Layer", 18.0, 5.0, 0.8, 0.8),
            Pad("U2", "2", "GND", "Bottom Layer", 18.0, 7.0, 0.8, 0.8),
        ],
    )


def test_intent_02_switcher_projects_cascade_into_bucks_and_boosts():
    intent = PowerIntent(
        schema_version="0.2",
        ground_nets=["GND"],
        regulators=[
            RegulatorIntent("J1", "VIN", 12.0, kind="source"),
            RegulatorIntent(
                "U1",
                "V5",
                5.0,
                kind="switcher",
                input_net="VIN",
                efficiency_pct=90.0,
                quiescent_current_a=0.005,
            ),
            RegulatorIntent(
                "U2",
                "V15",
                15.0,
                kind="switcher",
                input_net="V5",
                efficiency_pct=85.0,
                quiescent_current_a=0.002,
            ),
            # Unloaded branch should not cause power_flow failure.
            RegulatorIntent(
                "U3",
                "VAUX",
                3.3,
                kind="switcher",
                input_net="V5",
                efficiency_pct=88.0,
            ),
        ],
        loads=[
            LoadGroupIntent("U4", "V15", 0.2, ground_net="GND"),
        ],
    )

    projected = intent.with_declared_loads()
    assert len(projected.bucks) == 1
    assert projected.bucks[0] == BuckSpec("U1", "VIN", "V5", 0.9, 0.005)
    assert len(projected.boosts) == 1
    assert projected.boosts[0] == BoostSpec("U2", "V5", "V15", 0.85, 0.002)

    rails, summary = power_flow(projected.rails, [*projected.bucks, *projected.boosts])
    by_net = {r.net: r for r in rails}
    expected_v5_i = (15.0 * 0.2) / (0.85 * 5.0) + 0.002
    expected_vin_i = (5.0 * expected_v5_i) / (0.90 * 12.0) + 0.005
    assert math.isclose(by_net["V5"].max_current_a or 0.0, expected_v5_i, rel_tol=1e-6)
    assert math.isclose(by_net["VIN"].max_current_a or 0.0, expected_vin_i, rel_tol=1e-6)
    assert {item["refdes"] for item in summary} == {"U1", "U2"}


def test_explicit_buck_takes_precedence_over_projected_regulator():
    intent = PowerIntent(
        schema_version="0.2",
        regulators=[
            RegulatorIntent("J1", "VIN", 12.0, kind="source"),
            RegulatorIntent(
                "U1", "VDD", 3.3, kind="switcher", input_net="VIN", efficiency_pct=92.0
            ),
        ],
        loads=[LoadGroupIntent("U2", "VDD", 1.0)],
        bucks=[BuckSpec("U1", "VIN", "VDD", efficiency=0.80, quiescent_current_a=0.01)],
    )
    projected = intent.with_declared_loads()
    assert len(projected.bucks) == 1
    assert projected.bucks[0].efficiency == pytest.approx(0.80)


def test_unified_mlcc_derating_priority_and_pdntarget_consumption():
    board = _mini_board()
    comp = next(c for c in board.components if c.refdes == "C1")

    # Tier 3: board attributes estimate
    est = resolve_capacitor_derating(comp, 10e-6, 3.3)
    assert est["source"] == "estimate"
    assert est["effective_f"] < 10e-6

    # Tier 2: explicit c_at_bias overrides estimate
    meas = resolve_capacitor_derating(comp, 10e-6, 3.3, c_at_bias=4.2e-6)
    assert meas["source"] == "datasheet"
    assert meas["effective_f"] == pytest.approx(4.2e-6)

    # Tier 1: models.capacitors 4D spec overrides both c_at_bias and estimate
    model_dict = dict(
        nominal_f=10e-6,
        rated_v=6.3,
        dielectric="X5R",
        tolerance="10%",
        esr_ohm=0.008,
        esl_h=0.35e-9,
        kappa_rated=0.4,
        hours=1000,
    )
    expected_model = CapacitorModelSpec(**model_dict).derate(3.3, 40.0)
    mod = resolve_capacitor_derating(
        comp, 10e-6, 3.3, temperature_c=40.0, model_spec=model_dict, c_at_bias=4.2e-6
    )
    assert mod["source"] == "model"
    assert mod["effective_f"] == pytest.approx(expected_model["effective_f"])

    # Verify _auto_detect_decaps and evaluate_pdn_targets consume 0.2 models + switcher flow.
    intent = PowerIntent(
        schema_version="0.2",
        ambient_temp_c=40.0,
        ground_nets=["GND"],
        regulators=[
            RegulatorIntent("J1", "VIN", 12.0, kind="source"),
            RegulatorIntent(
                "U1", "VDD", 3.3, kind="switcher", input_net="VIN", efficiency_pct=90.0
            ),
        ],
        loads=[LoadGroupIntent("U2", "VDD", 0.5)],
        models={"capacitors": {"C1": model_dict}},
        c_at_bias={"C1": 4.2e-6},
    )
    decaps = _auto_detect_decaps(board, "GND", ["Top Layer", "Bottom Layer"], intent=intent)
    c1 = next(d for d in decaps if d.refdes == "C1")
    assert c1.capacitance_f == pytest.approx(expected_model["effective_f"])
    assert c1.esr_ohm == pytest.approx(0.008)

    report = evaluate_pdn_targets(board, intent, points=25)
    assert len(report["converters"]) == 1
    assert report["converters"][0]["refdes"] == "U1"
    u2_ic = next(item for item in report["ics"] if item["refdes"] == "U2")
    assert u2_ic["capacitors"][0]["refdes"] == "C1"
    assert u2_ic["capacitors"][0]["capacitance_nf"] == pytest.approx(
        expected_model["effective_f"] * 1e9, rel=1e-3
    )


def test_rails_only_01_intent_still_works_unchanged():
    intent = PowerIntent(
        schema_version="0.1",
        rails=[
            PowerRailIntent("VIN", 12.0, 0.0, ["J1"], ["U1"]),
            PowerRailIntent("VDD", 3.3, 1.0, ["U1"], ["U2"]),
        ],
        bucks=[BuckSpec("U1", "VIN", "VDD", 0.9)],
    )
    assert intent.with_declared_loads() is intent
