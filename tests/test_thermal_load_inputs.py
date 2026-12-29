"""The heat catalog must distinguish actual operating power from electrical limits."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.dc_precheck import resolve_precheck
from eprjphys.core.device_fields import device_attributes
from eprjphys.core.intent import (
    DevicePowerIntent,
    LoadGroupIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import BoardGeometry, Component, NetInfo, Pad, StackupLayer
from eprjphys.core.power_draft import _compute_device_dissipations
from eprjphys.demo import demo_board_path
from eprjphys.server.thermal_study import (
    _apply_operating_point,
    _component_catalog_index,
    _devices,
    _resolve_pinout_for_board,
    thermal_catalog,
)


def _board(attrs=None):
    parts = {
        "U139": ("RK3588", "BGA-1521", ("3V3", "1V8", "GND")),
        "U1": ("STM32F103C8T6", "LQFP-48", ("3V3", "GND")),
        "U2": ("AMS1117-3.3", "SOT-223", ("5V", "3V3", "GND")),
        "FB1": ("BLM18AG601SN1D", "L0603", ("5V", "FILTERED")),
        "Q1": ("TMG60N04DF", "DFN-3x3", ("5V", "LOAD", "PWM")),
        "Q3": ("TMG60N04DF", "DFN-3x3", ("5V", "LOAD", "PWM")),
        "R1": ("5mΩ", "R2512", ("LOAD", "HEATER")),
        "U3": ("MP1907A", "QFN-10", ("5V", "GND", "PWM")),
    }
    components, pads = [], []
    for x, (ref, (value, fp, pins)) in enumerate(parts.items()):
        components.append(
            Component(
                ref,
                ref,
                "Top",
                x,
                1,
                value=value,
                footprint_name=fp,
                attributes=device_attributes((attrs or {}).get(ref, {})),
            )
        )
        for y, net in enumerate(pins):
            pads.append(Pad(ref, str(y + 1), net, "Top", x, y, 0.5, 0.5))
    return BoardGeometry(
        name="power-load-regression",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        components=components,
        pads=pads,
        nets={p.net: NetInfo(p.net, is_ground=p.net == "GND") for p in pads},
    )


def _catalog(board, **kwargs):
    return {c["ref"]: c for c in thermal_catalog(board, **kwargs)["components"]}


def _chosen(catalog):
    return {
        ref: row["estimated_dissipation_w"]
        for ref, row in catalog.items()
        if row["auto_enable_heat"]
    }


def _power(board, ref, **kwargs):
    raw = {"refdes": ref, **kwargs}
    devices = _devices(board, [raw])
    resolved = _apply_operating_point(devices, {ref: raw}, _component_catalog_index(board))
    return resolved[0].dissipation_w


def test_same_example_on_import_with_or_without_intent_and_pinout():
    path = demo_board_path()
    board = load_board(path)
    builtin = load_power_intent(path.with_name("power-intent.yaml"))
    assert builtin.get_rail("3V3").stress_current_a == 0.5
    plan = resolve_precheck(
        builtin.get_rail("3V3"),
        voltage_v=3.3,
        current_a=None,
        sink_currents=None,
        sink_weights=None,
        temp_c=25,
    )
    assert plan.operating_current_a is None
    assert plan.excitation_a == plan.stress_current_a == 0.5
    assert plan.result(None, coupled=True)["thermal_basis"] == "copper_stress"
    assert _power(board, "U1", operating_current_a=0.004) == pytest.approx(0.0132)
    for pinout in (None, _resolve_pinout_for_board(board, source_path=path)):
        draft = draft_power_intent_from_board(board, pinout=pinout)
        for intent in (None, builtin, draft):
            rows = _catalog(board, intent=intent, pinout=pinout)
            assert _chosen(rows) == pytest.approx({"U1": 3.3 * 0.004, "LDO1": 0.007})
            for ref in ("U1", "LDO1"):
                assert rows[ref]["power_source"] == "assumed_scenario"
                assert "4 mA" in rows[ref]["power_basis"]
    builtin.get_rail("3V3").max_current_a = 8
    assert builtin.get_rail("3V3").stress_current_a is None
    assert _chosen(_catalog(board, intent=builtin)) == pytest.approx({"U1": 0.0132, "LDO1": 0.007})
    # A different assembly must never inherit the example's teaching point,
    # and instead falls back to unconfirmed typical active priors.
    changed = [
        replace(c, footprint_name="new footprint") if c.refdes == "U1" else c
        for c in board.components
    ]
    changed_rows = _catalog(replace(board, components=changed))
    assert _chosen(changed_rows) == pytest.approx({"U1": 0.0957, "LDO1": 0.0495}, rel=0.05)
    assert "4 mA" not in (changed_rows["U1"]["power_basis"] or "")
    assert changed_rows["U1"].get("power_confirmed") is False


def test_no_stress_rating_topology_or_legacy_guesses_become_heat():
    board = _board({"U1": {"Supply Current": "500 mA", "Rated Power": "2 W"}})
    legacy = {
        "method": "auto_power_v1",
        "load_provenance": {"U1.3V3": {"current_a": {"source": "board_attribute", "value": 0.5}}},
        "device_dissipation_w": {"U139": 2, "Q1": 5, "FB1": 0.5, "U2": 0.85},
        "device_power_basis": {
            "U139": "converter_est_loss: 12%",
            "Q1": "load_power: 5V*1A",
            "FB1": "converter_est_loss: 12%",
            "U2": "ldo_est_loss: 0.5A",
        },
    }
    intent = PowerIntent(
        rails=[
            PowerRailIntent(
                "3V3",
                3.3,
                max_current_a=0.5,
                supply_limit_a=3,
                suggested_current_a=0.2,
                sink_currents={"U1": 1},
                load_limits_a={"U1": 2},
                source_refs=["U2"],
                field_provenance={"max_current_a": {"purpose": "copper_stress", "value": 0.5}},
            )
        ],
        loads=[LoadGroupIntent("U1", "3V3", 0.5)],
        devices=[DevicePowerIntent("U2", dissipation_w=0.85, power_source="power_tree_derived")],
        analysis={"inference": legacy},
    )
    assert not intent.device_powers_dict()
    for draft in (None, intent):
        rows = _catalog(board, intent=draft)
        chosen = _chosen(rows)
        # Stress currents, max ratings, and legacy converter_est_loss must never become heat;
        # pass-through FETs, ferrites, and shunts remain unestimated without explicit current.
        for ref in ("FB1", "Q1", "Q3", "R1"):
            assert ref not in chosen
            assert rows[ref]["estimated_dissipation_w"] is None
        assert 0.05 <= chosen["U1"] <= 0.15  # STM32F103 active prior, never 0.5A*3.3V=1.65W or 2W
        assert chosen["U139"] >= 3.0  # RK3588 multi-watt SoC prior >> STM32F103
        assert "converter_est_loss" not in (rows["U139"]["power_basis"] or "")
        assert rows["U1"].get("power_confirmed") is False
        assert rows["U139"].get("power_confirmed") is False
        assert rows["U139"]["operating_voltage_v"] is None
        assert rows["FB1"]["current_model"] == "resistive"
        assert rows["FB1"]["resistance_ohm"] is None
        assert rows["U2"]["estimated_dissipation_w"] != pytest.approx(0.85)


def test_selected_power_including_zero_overrides_load_and_retains_provenance():
    board = _board({"U1": {"Actual Dissipation W": "10 mW"}, "U139": {"实际功耗": "3 W"}})
    assert _chosen(_catalog(board)) == pytest.approx({"U1": 0.01, "U139": 3})
    intent = PowerIntent(
        loads=[LoadGroupIntent("U1", "3V3", 0.5)],
        devices=[
            DevicePowerIntent("U1", 0, confirmed=True),
            DevicePowerIntent(
                "U139",
                2.5,
                confirmed=True,
                power_source="circuit_derived",
                power_basis="actual load",
            ),
            DevicePowerIntent("Q1", 0.4),  # hand-written intent
            DevicePowerIntent(
                "Q3", 1, estimated_dissipation_w=1, power_source="power_tree_derived"
            ),
        ],
    )
    rows = _catalog(board, intent=intent)
    assert _chosen(rows) == intent.device_powers_dict() == {"U139": 2.5, "Q1": 0.4}
    assert rows["U1"]["estimated_dissipation_w"] == 0
    assert rows["U1"]["needs_power_input"] is False
    assert rows["U139"]["power_source"] == "circuit_derived"
    assert rows["U139"]["power_basis"] == "actual load"
    assert rows["Q1"]["power_source"] == "user_manual"


def test_legacy_bulk_confirmed_estimates_and_source_only_in_field_provenance():
    board = _board()
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U2",
                0.85,
                estimated_dissipation_w=0.85,
                power_source="power_tree_derived",
                confirmed=True,
            ),
            DevicePowerIntent(
                "U139",
                0.2975,
                field_provenance={"dissipation_w": {"source": "power_tree_derived"}},
            ),
            DevicePowerIntent(
                "Q1",
                0.001,
                field_provenance={"estimated_dissipation_w": {"source": "heuristic_default"}},
            ),
            DevicePowerIntent(
                "Q3",
                0.001,
                estimated_dissipation_w=0.001,
                power_source="measured",
                confirmed=True,
            ),
        ]
    )
    assert intent.device_powers_dict() == _chosen(_catalog(board, intent=intent)) == {"Q3": 0.001}
    # The panel explicitly adopts a suggestion by preserving source and basis,
    # and removing its preview value. Editing the preview is a manual override.
    intent.devices[0].estimated_dissipation_w = None
    intent.devices[1].estimated_dissipation_w = 0.2975
    intent.devices[1].dissipation_w = 2
    rows = _catalog(board, intent=intent)
    assert _chosen(rows) == {"U2": 0.85, "U139": 2, "Q3": 0.001}
    assert rows["U2"]["power_source"] == "power_tree_derived"
    assert rows["U139"]["power_source"] == "user_manual"


def test_reopening_unconfirmed_draft_does_not_convert_estimates_to_real_loads(tmp_path):
    board = load_board(demo_board_path())
    draft = draft_power_intent_from_board(board)
    assert draft.loads and draft.devices
    path = tmp_path / "power-intent.yaml"
    dump_power_intent(draft, path)
    restored = load_power_intent(path)
    assert not restored.device_powers_dict()
    assert not any(restored.is_operating_load(load) for load in restored.loads)
    assert _chosen(_catalog(board, intent=restored)) == pytest.approx({"U1": 0.0132, "LDO1": 0.007})


def test_current_converts_to_self_heat_only():
    board = _board(
        {
            "U1": {"Operating Current A": "10 mA"},
            "U139": {"Actual Current A": "100 mA max"},
            "Q1": {"Rds(on)": "20mΩ", "实际工作电流": "2 A"},
            "FB1": {"DCR": "100mΩ", "Actual Current": "0.1 A"},
        }
    )
    assert _chosen(_catalog(board)) == pytest.approx({"U1": 0.033, "Q1": 0.08, "FB1": 0.001})
    assert _power(board, "U1", operating_current_a=0.01) == pytest.approx(0.033)
    assert _power(board, "U139", operating_current_a=1, operating_voltage_v=1.8) == 1.8
    assert _power(board, "U139", dissipation_w=5) == 5
    assert _power(board, "U2", output_current_a=0.1) == pytest.approx(1.7 * 0.1 + 5 * 0.005)
    assert _power(board, "U2", operating_current_a=0) == pytest.approx(5 * 0.005)
    assert _power(
        board,
        "Q3",
        operating_current_a=2,
        resistance_ohm=0.025,
        operating_voltage_v=5,
        dissipation_w=0.1,
    ) == pytest.approx(0.1)
    with pytest.raises(ValueError, match="不一致"):
        _power(board, "Q3", operating_current_a=2, resistance_ohm=0.025, dissipation_w=10)
    with pytest.raises(ValueError, match="工作电压"):
        _power(board, "U139", operating_current_a=1)
    with pytest.raises(ValueError, match="电阻"):
        _power(_board(), "FB1", operating_current_a=1)
    with pytest.raises(ValueError, match="自身损耗"):
        _power(board, "U3", operating_current_a=1, operating_voltage_v=5)
    with pytest.raises(ValueError, match="只能填一种"):
        _power(board, "U2", output_current_a=1, operating_current_a=1)
    for value in (-1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            _power(board, "U1", operating_current_a=value)
    explicit = _board({"U139": {"Operating Voltage V": "900mV", "Operating Current A": "2 A"}})
    assert _chosen(_catalog(explicit)) == pytest.approx({"U139": 1.8})


def test_only_actual_connected_load_currents_are_combined():
    intent = PowerIntent(
        loads=[
            LoadGroupIntent("U139", "3V3", 0.1, confirmed=True),
            LoadGroupIntent("U139", "1V8", 0.2, confirmed=True),
            LoadGroupIntent("U139", "5V", 1, confirmed=True),  # wrong board
            LoadGroupIntent("Q1", "5V", 1, confirmed=True),
            LoadGroupIntent("FB1", "5V", 1, confirmed=True),
            LoadGroupIntent("U2", "5V", 1, confirmed=True),
            LoadGroupIntent("U1", "3V3", 0.1),  # automatic suggestion
        ],
        analysis={"inference": {"method": "auto_power_v1"}},
    )
    assert _chosen(_catalog(_board(), intent=intent)) == pytest.approx({"U139": 0.69})


def test_ldo_requires_output_current_and_uses_declared_quiescent_current():
    board = _board({"U2": {"Operating Current": "5 mA", "Supply Current": "0.5 A"}})
    rows = _catalog(board)
    # Neither ambiguous 'Operating Current' nor 'Supply Current' rating on an LDO
    # may be promoted to an explicit confirmed/board-derived selection (0.85 W).
    assert rows["U2"]["power_source"] not in {"board_attribute", "circuit_derived", "user_manual"}
    assert rows["U2"]["estimated_dissipation_w"] != pytest.approx(1.7 * 0.5)
    assert rows["U2"].get("power_confirmed") is False
    board = _board({"U2": {"实际输出电流": "10 mA", "Iq": "1 mA"}})
    assert _chosen(_catalog(board)) == pytest.approx({"U2": 0.022})
    assert _power(board, "U2", dissipation_w=None, operating_current_a=0.01) == pytest.approx(0.022)


def test_typed_power_chain_conserves_input_across_link_ldo_and_terminal_load():
    tree = SimpleNamespace(
        models={},
        series_links=[
            dict(refdes="FB1", input_net="5V", output_net="RAW", resistance_ohm=0.2, diode=None)
        ],
        regulators=[
            dict(
                refdes="U2",
                input_net="RAW",
                output_net="3V3",
                voltage_v=3.3,
                kind="ldo",
                quiescent_current_a=0.005,
            )
        ],
        loads=[dict(refdes="U1", net="3V3", current_a=0.1)],
    )
    heat, basis = _compute_device_dissipations(
        tree,
        ["5V", "RAW", "3V3"],
        {"5V": 5, "RAW": 5, "3V3": 3.3},
        {"RAW": {"U2": 0.105}, "3V3": {"U1": 0.1}},
    )
    assert heat["U1"] == pytest.approx(0.33)
    assert heat["FB1"] == pytest.approx(0.105**2 * 0.2)
    assert basis["U2"].startswith("ldo_loss:")
    assert sum(heat.values()) == pytest.approx(5 * 0.105)


@pytest.mark.parametrize("dcr", [0.045, 0.75])
def test_efficiency_budget_is_spent_once_including_coil_and_duplicate_sink_roles(dcr):
    # The same physical stage occurs both in a typed topology and as a sink
    # in a flattened power path. Neither U2 nor its coil consumes Vout*Iout.
    tree = SimpleNamespace(
        models={},
        series_links=[dict(refdes="L1", input_net="SW", output_net="3V3", resistance_ohm=dcr)],
        regulators=[
            dict(
                refdes="U2",
                input_net="12V",
                output_net="3V3",
                voltage_v=3.3,
                kind="switcher",
                efficiency_pct=90.0,
                quiescent_current_a=0.003,
                phases=[dict(refdes="L1", resistance_ohm=dcr)],
            )
        ],
        loads=[
            dict(refdes="U1", net="3V3", current_a=2.0),
            dict(refdes="U2", net="12V", current_a=0.614),
            dict(refdes="L1", net="3V3", current_a=2.0),
        ],
    )
    heat, basis = _compute_device_dissipations(
        tree,
        ["12V", "SW", "3V3"],
        {"12V": 12, "SW": 3.3, "3V3": 3.3},
        {"3V3": {"U1": 2}},
    )
    assert sum(heat.values()) == pytest.approx(3.3 * 2 / 0.9 + 12 * 0.003)
    assert heat["U1"] == pytest.approx(6.6)
    assert basis["U2"].startswith("switcher_loss:")
    if dcr == 0.045:
        assert heat["L1"] == pytest.approx(4 * dcr)
        assert "Pcoil" in basis["U2"]
    else:
        # This DCR is inconsistent with the efficiency. Use the stage total
        # alone instead of assigning more heat than the available input.
        assert "L1" not in heat and "inconsistent" in basis["U2"]
