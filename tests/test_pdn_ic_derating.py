import pytest

from eprjphys.core.capacitor_derating import derate_capacitor
from eprjphys.core.intent import BoostSpec, BuckSpec, PowerRailIntent, power_intent_from_dict
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets, power_flow


def test_derating_and_mask():
    cap = Component("C1", "c", "F", 1, 0, footprint="0402", value="10uF X5R 6.3V")
    result = derate_capacitor(cap, 10e-6, 3.3)
    assert 0 < result["effective_f"] < 10e-6
    assert (
        derate_capacitor(Component("C2", "c", "F", 0, 0, value="100p C0G"), 1e-10, 5)["effective_f"]
        == 1e-10
    )
    board = BoardGeometry(
        "decap",
        stackup=[StackupLayer("F", 0, "copper", 35e-6)],
        components=[cap],
        pads=[
            Pad(ref, str(i), net, "F", i, 0, 0.4, 0.4)
            for i, (ref, net) in enumerate([("U1", "VDD"), ("C1", "VDD"), ("C1", "GND")])
        ],
    )
    intent = power_intent_from_dict(
        dict(
            rails=[dict(net="VDD", load_refs=["U1"], nominal_voltage_v=3.3, max_current_a=1)],
            c_at_bias={"C1": 4e-6},
        )
    )
    info = evaluate_pdn_targets(board, intent, ripple_pct=3, step_a=0.5)["ics"][0]
    assert info["target_ohm"][0] == pytest.approx(0.198)
    assert info["capacitors"][0]["capacitance_nf"] == 4000
    assert info["violations"]

    grouped = power_intent_from_dict(
        dict(
            regulators=[dict(refdes="U9", output_net="VDD", voltage_v=3.3)],
            loads=[dict(refdes="U1", net="VDD", current_a=0.5)],
            c_at_bias={"C1": 4e-6},
        )
    )
    repeated = evaluate_pdn_targets(board, grouped, ripple_pct=3)["ics"][0]
    assert repeated["target_ohm"] == info["target_ohm"]
    assert repeated["z_ohm"] == info["z_ohm"]
    assert not grouped.rails


def test_switcher_power_and_cycle():
    rails = [
        PowerRailIntent("vin", 12, 0),
        PowerRailIntent("v5", 5, 0.1),
        PowerRailIntent("v9", 9, 1),
    ]
    converters = [BuckSpec("U1", "vin", "v5", None, 0.002), BoostSpec("U2", "v5", "v9", 0.9)]
    out, losses = power_flow(rails, converters)
    assert out[0].max_current_a == pytest.approx(10.5 / (12 * 0.85) + 0.002)
    assert losses[1]["source"] == "estimate"
    assert sum(device["loss_w"] for device in losses) == pytest.approx(
        out[0].max_current_a * 12 - 9.5
    )
    assert rails[0].max_current_a == 0
    with pytest.raises(ValueError, match="Cycle"):
        power_flow(rails, [*converters, BoostSpec("U3", "v9", "vin")])
