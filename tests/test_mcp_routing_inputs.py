"""Check request contracts independently of a live editor and physical solvers."""

import pytest
from pydantic import ValidationError

from eprjphys.mcp.routers import remedy, workbench
from eprjphys.mcp.schemas.remedy import (
    RemedyAnchorsRequest,
    RemedyMeanderRequest,
    RemedyOutcomeRequest,
    RemedyWhatifRequest,
)
from eprjphys.mcp.schemas.workbench import (
    WorkbenchOrchestrateRequest,
    WorkbenchSavepointRequest,
)
from eprjphys.services.remedy_service import _routing_output_paths


def test_descriptions_and_live_write_metadata():
    for router in (workbench.router, remedy.router):
        for tool in router.tools:
            schema = tool.input_schema
            for obj in (schema, *schema.get("$defs", {}).values()):
                for key, prop in obj.get("properties", {}).items():
                    assert prop.get("description"), (tool.name, key)
            assert "top_n" not in tool.input_schema["properties"]
            if tool.meta.annotations.destructive_hint:
                assert not tool.meta.annotations.read_only_hint
                assert tool.meta.lane == "write"
    by_model = {t.request_model: t.meta for r in (workbench.router, remedy.router) for t in r.tools}
    assert by_model[WorkbenchOrchestrateRequest].needs_live_eda({"board_ref": "c_saved"})
    for key in ("board_path", "board_ref", "board_token"):
        assert not by_model[RemedyAnchorsRequest].needs_live_eda({key: "saved"})
    assert by_model[RemedyAnchorsRequest].needs_live_eda({"target_client_id": "panel"})
    for model in (RemedyOutcomeRequest, RemedyAnchorsRequest):
        assert not by_model[model].annotations.read_only_hint
        assert not by_model[model].annotations.destructive_hint


@pytest.mark.parametrize("model", [RemedyAnchorsRequest, WorkbenchOrchestrateRequest])
def test_anchor_inputs(model):
    request = model(
        anchors=[dict(node_id="a", x_mm=0, y_mm=0, layer="TopLayer")], avoid_nodes_mm=[[0, 1, 0.2]]
    )
    assert request.model_dump(mode="json")["avoid_nodes_mm"] == [[0, 1, 0.2]]
    for value in ([[0, 1]], [[0, 1, -1]], [[0, True, 1]]):
        with pytest.raises(ValidationError):
            model(avoid_nodes_mm=value)


def test_nested_remedy_payloads(monkeypatch):
    monkeypatch.setattr(remedy, "run_remedy_whatif", lambda **kwargs: kwargs)
    via = dict(x_mm=0, y_mm=1, pad_mm=0.8)
    edits = [dict(trace_index=0, target_width_mm=0.75)]
    req = RemedyWhatifRequest(
        limit=3, candidate_patches=edits, candidate_vias=[via], pdn={"points": 71}
    )
    result = remedy.handle_remedy_whatif(req, None, None)
    assert "patches" not in result
    assert result["candidate_patches"] == edits
    assert result["candidate_vias"] == [via]
    assert result["pdn"] == {"points": 71}
    assert result["top_n"] == 3
    for args in [
        {"pdn": {"band_hz": [2, 1]}},
        {"pdn": {"points": 8194}},
        {"candidate_vias": [{"x_mm": 1}]},
        {"candidate_vias": [{**via, "dril_mm": 1}]},
        {"candidate_patches": [{"trace_index": True}]},
        {"catalog": {"bad": {"rated_v": 2}}},
        {"limit": 201},
        {"top_n": 2},
    ]:
        with pytest.raises(ValidationError):
            RemedyWhatifRequest(**args)


def test_comparison_and_savepoint_mappings(monkeypatch):
    monkeypatch.setattr(remedy, "run_remedy_outcome", lambda **kwargs: kwargs)
    delta = {"net": "VCC", "max_drop_mv": -0.2}
    patches = [dict(patch_id="a", status="applied")]
    req = RemedyOutcomeRequest(expected_delta=delta, applied_patches=patches, limit=4)
    args = remedy.handle_remedy_outcome(req, None)
    assert "board_ref" not in args
    assert args["expected_delta"] == delta and args["applied_patches"] == patches
    assert args["top_n"] == 4
    monkeypatch.setattr(workbench, "run_workbench_savepoint", lambda runtime, **kwargs: kwargs)
    req = WorkbenchSavepointRequest(expected_head="unborn", message="initial", review={"limit": 5})
    result = workbench.handle_workbench_savepoint(req, None)
    assert result["review"] == {"top_n": 5}


def test_validate_all_route_outputs_before_writing(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    source = tmp_path / "source.dsn"
    output = tmp_path / "controlled.dsn"
    source.write_text("unmodified")
    assert _routing_output_paths(source, output, None, True) == (output, output.with_suffix(".ses"))
    for dsn, ses in [
        (source, None),
        (output, tmp_path.parent / "out.ses"),
        (output, tmp_path / ".git" / "out.ses"),
        (output, source),
    ]:
        with pytest.raises(ValueError):
            _routing_output_paths(source, dsn, ses, True)
    assert not output.exists()
    assert source.read_text() == "unmodified"


def test_meander_geometry_guards():
    RemedyMeanderRequest(avoid_nodes_mm=[[0, 0, 0]])
    with pytest.raises(ValidationError):
        RemedyAnchorsRequest(avoid_nodes_mm=[[0, 0, 0]])
    for payload in (
        {"spacing_mm": True},
        {"arc_segments": 1},
        {"max_amplitude_mm": 0.1},
        {"preferred_amplitude_mm": 1, "max_amplitude_mm": 0.5},
        {"spacing_ratio": float("inf")},
    ):
        with pytest.raises(ValidationError):
            RemedyMeanderRequest(**payload)


def test_savepoint_full_intent_path(monkeypatch, tmp_path):
    monkeypatch.setattr(workbench, "run_workbench_savepoint", lambda runtime, **kwargs: kwargs)
    path = tmp_path / "power-intent.yaml"
    path.write_text("ground_nets: [GND]\nc_at_bias: {C10: 0.000001}\n")
    common = dict(message="initial", expected_head="unborn")
    request = WorkbenchSavepointRequest(**common, intent_path=str(path))
    payload = workbench.handle_workbench_savepoint(request, None)
    assert payload["intent"] == {"ground_nets": ["GND"], "c_at_bias": {"C10": 1e-6}}
    request = WorkbenchSavepointRequest(**common, intent={"ambient_temp_c": 15})
    assert workbench.handle_workbench_savepoint(request, None)["intent"] == {"ambient_temp_c": 15}
    with pytest.raises(ValueError, match="intent_path"):
        workbench.handle_workbench_savepoint(
            WorkbenchSavepointRequest(**common, intent={}, intent_path=str(path)), None
        )


def test_patch_preview_canonical_inputs():
    schema = RemedyWhatifRequest.model_json_schema()
    assert "patches" not in schema["properties"]
    assert "board_ref" not in RemedyOutcomeRequest.model_fields
    via = schema["$defs"]["CandidateVia"]
    assert set(via["required"]) == {"x_mm", "y_mm"}
    assert set(via["properties"]) == {
        "x_mm",
        "y_mm",
        "start_layer",
        "end_layer",
        "net",
        "drill_mm",
        "pad_mm",
    }
    assert "params" not in schema["$defs"]["CandidatePatch"]["properties"]
    for args, expected in (
        ({"patches": []}, "candidate_patches"),
        ({"candidate_vias": [dict(x_mil=10, y_mil=20)]}, "x_mm"),
        ({"candidate_patches": [dict(kind="widen_trace", params={})]}, "patch_refs"),
    ):
        with pytest.raises(ValidationError, match=expected):
            RemedyWhatifRequest(**args)
    with pytest.raises(ValidationError, match="before_board_ref"):
        RemedyOutcomeRequest(board_ref="c_old")
    with pytest.raises(ValidationError, match="128"):
        RemedyWhatifRequest(
            patch_refs=["p_old"] * 128, candidate_patches=[dict(trace_index=0, target_width_mm=1)]
        )
