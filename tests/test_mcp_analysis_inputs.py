"""MCP input contracts and service handoff, independent of public tool naming."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from eprjphys.mcp.design_plan import DesignPlanError
from eprjphys.mcp.gate_intent import resolve_gate_intent
from eprjphys.mcp.routers import board, gate, power, signal, unsafe
from eprjphys.mcp.schemas import macro, vcs
from eprjphys.mcp.schemas.common import build_tool_input_schema
from eprjphys.mcp.schemas.gate_inputs import FullIntent, GateIntent
from eprjphys.mcp.schemas.intent import IntentDraftRequest
from eprjphys.mcp.schemas.unsafe import UnsafeEdaApiRequest
from eprjphys.services.macro_service import _build_step_executor
from eprjphys.solvers.gnd_return import parse_gnd_scan_config


@pytest.mark.parametrize(
    ("model", "invalid"),
    [
        (board.BoardReadinessRequest, {"config": {"category": "thermal"}}),
        (
            board.BoardHazardsRequest,
            {
                "config": {
                    "internal_links": [
                        {"ref": "U1", "pins": ["1", "2"], "evidence": "sheet", "pin": "1"}
                    ]
                }
            },
        ),
        (signal.SignalWaveformRequest, {"config": {"profile_overrides": {"rate_gpbs": 1}}}),
        (signal.SignalWaveformRequest, {"config": {"compare": True}}),
        (signal.SignalFabbandRequest, {"config": {"process": {"width_pct": 101}}}),
        (
            signal.SignalTradeoffRequest,
            {"config": {"candidates": [{"width_mm": 1, "gap_mm": 2, "gpa_mm": 3}]}},
        ),
        (
            signal.SignalXtalkRequest,
            {"config": {"source_tones": {"A": {"frequency_hz": 1, "voltage_rms": 2}}}},
        ),
        (
            signal.SignalGndnoiseRequest,
            {"victims": [{"x_mm": 0, "y_mm": 1, "noise_budget_mv": 1, "pni": "3"}]},
        ),
        (
            power.PowerCrosstalkRequest,
            {"config": {"receivers": {"CLK": {"family": "unrecognized"}}}},
        ),
        (power.PowerZprofileRequest, {"config": {"switch_net": "SW"}}),
        (
            power.PowerViastudyRequest,
            {"config": {"candidate_vias": [{"x_mm": 0, "y_mm": 0, "dril_mm": 1}]}},
        ),
        (
            power.PowerViastudyRequest,
            {
                "config": {
                    "joint_synthesis": {
                        "budget": {"K": 1},
                        "candidates": {"vias": [{"x_mm": 0, "y_mm": 1, "dril_mm": 1}]},
                    }
                }
            },
        ),
        (
            power.PowerViastudyRequest,
            {"config": {"joint_synthesis": {"budget": {"M": 30, "W": 20}}}},
        ),
        (
            power.PowerViastudyRequest,
            {
                "config": {
                    "joint_synthesis": {"budget": {"K": 1}, "targets": {"drop_mv": 1}},
                    "candidate_vias": [],
                }
            },
        ),
        (gate.GatePadcheckRequest, {"rules": {"short_warn_mm": 1, "short_warn_m": 1}}),
        (gate.GateDfmRequest, {"rules": {"clearence_mm": 1}}),
        (
            gate.GateAssertionsRequest,
            {"placement_review": {"rows": [{"refs": ["C1", "C2"], "axis": "z"}]}},
        ),
        (gate.GateVerdictRequest, {"layout_limits": {"LAY_PROTECTION_STUBX": True}}),
        (gate.GateVerdictRequest, {"host_drc": {"violations": [{"severety": "warning"}]}}),
        (FullIntent, {"rails": [{"net": "VCC", "max_curent_a": 1}]}),
        (
            FullIntent,
            {
                "regulators": [
                    {
                        "refdes": "U1",
                        "output_net": "VCC",
                        "voltage_v": 1,
                        "phases": [{"refdes": "U1", "pnis": ["1"]}],
                    }
                ]
            },
        ),
        (
            macro.MacroLaunchRequest,
            {"plan": {"steps": [{"id": "x", "tool": "probe", "depend_on": []}]}},
        ),
        (IntentDraftRequest, {"board_path": "board.epro2", "netlist_path": "pins.json"}),
        (vcs.WatermarkExtractRequest, {"path": "marked.txt"}),
    ],
)
def test_reject_unknown_or_invalid_options(model, invalid):
    with pytest.raises(ValidationError):
        model.model_validate(invalid)


@pytest.mark.parametrize(
    ("router", "model", "handler", "service", "config", "internal"),
    [
        (
            signal,
            signal.SignalExposureRequest,
            signal.handle_signal_exposure,
            "run_signal_exposure",
            {"limit": 4, "source_tones": {"CLK": {"frequency_hz": 1000, "current_ma_rms": 0}}},
            "top_n",
        ),
        (
            power,
            power.PowerCrosstalkRequest,
            power.handle_power_crosstalk,
            "run_power_crosstalk",
            {"limit": 4, "receivers": {"N": {"family": "lvds", "input_pf": 2}}},
            "top_k",
        ),
    ],
)
def test_dispatch_only_supplied_options(
    monkeypatch, router, model, handler, service, config, internal
):
    monkeypatch.setattr(
        router,
        "resolve_request_board_source",
        lambda *a, **kw: SimpleNamespace(board_path=Path("demo.epro2")),
    )
    monkeypatch.setattr(router, "mint_and_cache_board_ref", lambda *a, **kw: "c_demo")
    monkeypatch.setattr(router, service, lambda path, **kw: kw)
    req = model.model_validate({"board_path": "demo.epro2", "config": config})
    out = handler(req, None)
    expected = dict(config)
    expected[internal] = expected.pop("limit")
    assert out["config"] == expected
    assert out["board_ref"] == "c_demo"
    assert handler(model(board_path="demo.epro2"), None)["config"] is None


def test_distinct_study_schemas():
    fab = build_tool_input_schema(signal.SignalFabbandRequest)
    wave = build_tool_input_schema(signal.SignalWaveformRequest)
    assert "process" in fab["$defs"]["FabBandOptions"]["properties"]
    props = wave["$defs"]["WaveformOptions"]["properties"]
    assert "compare" not in props and "equalization" in props
    assert "points" in props
    assert wave["properties"]["config"]["description"] != fab["properties"]["config"]["description"]


def test_port_readback_preserves_units_and_empty_lists():
    raw = {
        "aggressors": [
            {"x_mm": 2, "y_mm": 3, "fundamental_mhz": 1.5, "trace_path_mm": [[1, 2], [2, 3]]}
        ],
        "victims": [],
    }
    req = signal.SignalGndnoiseRequest.model_validate(raw)
    cfg = parse_gnd_scan_config(req.model_dump(mode="json", exclude_none=True))
    assert cfg.aggressors[0].fundamental_hz == 1500000
    assert cfg.aggressors[0].trace_path_mm == ((1, 2), (2, 3))
    assert cfg.victims == [] or cfg.victims == ()


def test_gate_canonical_handoff(monkeypatch, tmp_path):
    path = tmp_path / "power-intent.yaml"
    path.write_text(
        "schema_version: 1\nrails:\n  - net: VCC\nloads:\n  - refdes: U1\n    net: VCC\n",
        encoding="utf8",
    )
    req = gate.GateVerdictRequest(
        board_path="demo.epro2",
        intent_path=str(path),
        limit=9,
        rule_overrides={"include_soldermask": False},
        layout_limits={"LAY_PROTECTION_STUB": {"enabled": False}},
    )
    monkeypatch.setattr(gate, "run_gate_verdict", lambda **kw: kw)
    out = gate.handle_gate_verdict(req, None, None)
    assert out["intent"] == {
        "schema_version": 1,
        "rails": [{"net": "VCC"}],
        "loads": [{"net": "VCC", "refdes": "U1"}],
    }
    assert out["rule_overrides"] == {"include_soldermask": False}
    assert out["layout_limits"] == {"LAY_PROTECTION_STUB": {"enabled": False}}
    assert out["top_n"] == 9
    assert resolve_gate_intent(GateIntent(ground_nets=["GND"]), None) == {"ground_nets": ["GND"]}
    with pytest.raises(ValueError, match="either"):
        resolve_gate_intent(GateIntent(), str(path))
    for bad in ("relative.txt", r"\\share\external\intent.yaml", "missing.yml"):
        with pytest.raises(ValueError):
            resolve_gate_intent(None, bad)
    path.write_text("rails:\n  - net: VCC\n    currnet_a: 1\n", encoding="utf8")
    with pytest.raises(ValueError, match="currnet_a"):
        resolve_gate_intent(None, str(path))


def test_unsafe_policy_preflight_is_never_macro_callable():
    check = next(tool for tool in unsafe.router.tools if tool.request_model is UnsafeEdaApiRequest)
    assert check.meta.unsafe and check.meta.annotations.read_only_hint
    assert not check.meta.annotations.destructive_hint
    assert not check.meta.requires_live_eda
    executor = _build_step_executor(runtime=None, catalog={check.name: check}, outer_call_ctx=None)
    with pytest.raises(DesignPlanError, match="forbidden"):
        executor(check.name, {"api_path": "example.read"})


def test_dynamic_payloads_are_json_only():
    req = macro.MacroLaunchRequest(
        plan=[
            {"id": "x", "tool": "probe", "arguments": {"nets": ["CLK"], "extras": [None, 1, False]}}
        ]
    )
    assert req.plan[0].arguments["extras"] == [None, 1, False]
    with pytest.raises(ValidationError):
        UnsafeEdaApiRequest(api_path="example", kwargs={"not_json": object()})


@pytest.mark.parametrize(
    ("model", "bad"),
    [
        (power.PowerPdntargetRequest, {"nets": ["3V3"]}),
        (board.BoardHazardsRequest, {"nets": ["GND"]}),
        (board.BoardReadinessRequest, {"nets": ["CLK"]}),
        (
            board.BoardHazardsRequest,
            {"config": {"internal_links": [{"ref": "J1", "pins": [1, "1"], "evidence": "pinout"}]}},
        ),
        (power.PowerPdntargetRequest, {"config": {"mask": [[100, 1], [50, 2]]}}),
        (signal.SignalTradeoffRequest, {"nets": ["CLK", "CLK"]}),
        (signal.SignalLoopstudyRequest, {"config": {"frequency_hz": 1e6, "include_fields": True}}),
        (
            signal.SignalLoopstudyRequest,
            {"config": {"frequency_hz": 1e6, "frequencies_hz": [1e6, 2e6]}},
        ),
        (
            signal.SignalLoopstudyRequest,
            {"config": {"joint_synthesis": {"budget": {"W": 1}, "ac": {"include_decaps": False}}}},
        ),
        (
            signal.SignalLoopstudyRequest,
            {"config": {"joint_synthesis": {"budget": {"W": 1}}, "capacitance_f": {"C1": 1e-6}}},
        ),
        (
            signal.SignalGndnoiseRequest,
            {"aggressors": [{"x_mm": 2, "y_mm": 1, "fundamental_mhz": 1, "fundamental_hz": 1e6}]},
        ),
        (gate.GateDfmRequest, {"design": {"parts": []}}),
        (gate.GateAssertionsRequest, {"design": {"pcb": {}}}),
        (gate.GateElectricalRequest, {"design": {"pcb": {"rules": {}}}}),
    ],
)
def test_reject_ignored_options(model, bad):
    with pytest.raises(ValidationError):
        model.model_validate(bad)


def test_real_draft_is_reusable_for_file_signoff(tmp_path):
    from eprjphys.pipeline import run_draft_intent

    demo = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
    output = tmp_path / "power-intent.yaml"
    run_draft_intent(demo, output)
    settings = resolve_gate_intent(None, str(output))
    assert settings["rails"] and settings["loads"]
    assert (
        FullIntent.model_validate(settings).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        == settings
    )


def test_inline_design_options_use_service_keys(monkeypatch):
    monkeypatch.setattr(gate, "run_gate_assertions", lambda **kw: kw)
    service = {"from": "U1", "to": "C2", "max_distance_mm": 3}
    req = gate.GateAssertionsRequest(placement_review={"services": [service]})
    result = gate.handle_gate_assertions(req, None)
    assert result["placement_review"] == {"services": [service]}


def test_limited_inline_intent_and_full_yaml_have_the_same_service_shape(tmp_path):
    raw = {"rails": [{"net": "VCC", "max_current_a": 0.2, "confirmed": False}]}
    path = tmp_path / "intent.yml"
    import json

    path.write_text(json.dumps(raw), encoding="utf8")
    assert resolve_gate_intent(None, str(path)) == resolve_gate_intent(
        GateIntent.model_validate(raw), None
    )
    path.write_text("analysis:\n  top_k: 3\n", encoding="utf8")
    assert resolve_gate_intent(None, str(path)) == {"analysis": {"top_k": 3}}
