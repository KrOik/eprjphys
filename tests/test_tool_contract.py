"""Exercise the published MCP surface and the shared CLI/MCP review guard."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Literal

import pytest
from jsonschema import Draft202012Validator
from mcp import types
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from conftest import open_mcp_session
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import apply_payload_budget_guardrail
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.common import (
    McpRequestModel,
    build_tool_input_schema,
    build_tool_output_schema,
)
from eprjphys.mcp.server import create_mcp_server
from eprjphys.mcp.toolsets import DYNAMIC_DISCOVERY_TOOL_NAMES
from eprjphys.naming import MCP_COMMANDS

ROOT = Path(__file__).resolve().parents[1]


def _checker():
    file = ROOT / "scripts" / "check_tool_contract.py"
    spec = importlib.util.spec_from_file_location("check_tool_contract", file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_command_table_and_review_budget():
    report, errors = _checker().review()
    assert errors == []
    assert report["all_tools"] == len(MCP_COMMANDS)
    assert report["initial_tools"] == len(DYNAMIC_DISCOVERY_TOOL_NAMES)
    assert report["anyOf"] < 200
    assert report["live_or_conditional"] >= 10


def test_doc_update_preserves_handwritten_rules(tmp_path, monkeypatch):
    review = _checker()
    doc = tmp_path / "rules.md"
    generated = review.BEGIN + "\nnew table\n" + review.END
    doc.write_text(f"before\n{review.BEGIN}\nold\n{review.END}\nafter\n", "utf-8")
    monkeypatch.setattr(review, "CONTRACT", doc)
    assert not review.update_document(generated)
    assert review.update_document(generated, write=True)
    assert doc.read_text("utf-8") == f"before\n{generated}\nafter\n"
    assert review.update_document(generated)


@pytest.mark.integration
def test_review_fields_enforces_path_metadata_and_allows_non_filesystem_exemptions():
    from types import SimpleNamespace

    from eprjphys.core.path_anchoring import PATH_KIND_PATH_LIST, PATH_METADATA_KEY, path_extra

    checker = _checker()

    class UnannotatedPaths(McpRequestModel):
        manifest_path: str | None = Field(default=None, description="Manifest YAML.")
        extra_files: list[str] | None = Field(default=None, description="Extra files.")
        annotated_dir: str | None = Field(
            default=None, description="Output dir.", json_schema_extra=path_extra()
        )
        annotated_paths: list[str] | None = Field(
            default=None,
            description="Input paths.",
            json_schema_extra=path_extra(PATH_KIND_PATH_LIST),
        )
        skip_return_path: bool = Field(default=False, description="Skip return.")
        return_paths: list[tuple[str, str]] | None = Field(
            default=None, description="Structured return pairs."
        )

    tool = SimpleNamespace(
        name="eprjphys_test_paths",
        input_schema=build_tool_input_schema(UnannotatedPaths),
    )
    errors = checker.review_fields(tool)
    assert errors == [
        f"eprjphys_test_paths.manifest_path needs {PATH_METADATA_KEY} metadata",
        f"eprjphys_test_paths.extra_files needs {PATH_METADATA_KEY} metadata",
    ]

    class ExemptApiPath(McpRequestModel):
        api_path: str = Field(description="Dotted API path.")

    exempt_tool = SimpleNamespace(
        name="eprjphys_unsafe_check_eda_api",
        input_schema=build_tool_input_schema(ExemptApiPath),
    )
    assert checker.review_fields(exempt_tool) == []

    # Every registered tool in the live catalog must satisfy review_registry with the path guard.
    tools = create_mcp_server(enable_unsafe=True).catalog.all_tools
    assert checker.review_registry(tools) == []


@pytest.mark.integration
def test_review_registry_delegates_write_lane_safety_flags():
    from dataclasses import replace

    router = DomainRouter("plan")

    @router.tool("delegated", read_only=False, destructive=True, delegates_write_lane=True)
    def _delegated():
        return {}

    @router.tool("normal_default")
    def _normal_default():
        return {}

    by_name = {tool.name: tool for tool in router.tools}
    assert by_name["eprjphys_plan_delegated"].meta.delegates_write_lane is True
    assert by_name["eprjphys_plan_normal_default"].meta.delegates_write_lane is False

    checker = _checker()
    base_tools = create_mcp_server(enable_unsafe=True).catalog.all_tools
    target_name = "eprjphys_plan_run"

    def _with_target_meta(**meta_overrides):
        return tuple(
            replace(tool, meta=replace(tool.meta, **meta_overrides))
            if tool.name == target_name
            else tool
            for tool in base_tools
        )

    # Valid: destructive on normal lane with delegates_write_lane=True and read_only_hint=False.
    assert checker.review_registry(base_tools) == []

    # Invalid: destructive non-delegating tool on normal lane.
    non_delegating = _with_target_meta(lane="normal", delegates_write_lane=False)
    assert checker.review_registry(non_delegating) == [f"Conflicting safety flags: {target_name}"]

    # Invalid: delegates_write_lane=True on a read-only tool.
    read_only_delegating = _with_target_meta(
        lane="normal",
        delegates_write_lane=True,
        annotations=types.ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    assert checker.review_registry(read_only_delegating) == [
        f"Conflicting safety flags: {target_name}"
    ]

    # Invalid: delegates_write_lane=True on a write-lane tool.
    write_lane_delegating = _with_target_meta(lane="write", delegates_write_lane=True)
    assert checker.review_registry(write_lane_delegating) == [
        f"Conflicting safety flags: {target_name}"
    ]


def test_review_reports_doc_drift_alongside_registry_errors(tmp_path, monkeypatch):
    checker = _checker()
    doc = tmp_path / "tool-contract.md"
    stale_content = f"header\n{checker.BEGIN}\nstale table\n{checker.END}\nfooter\n"
    doc.write_text(stale_content, encoding="utf-8")
    monkeypatch.setattr(checker, "CONTRACT", doc)
    monkeypatch.setattr(
        checker,
        "review_registry",
        lambda _tools: ["Conflicting safety flags: eprjphys_plan_run"],
    )
    monkeypatch.setattr(checker, "review_references", lambda _valid: [])

    _, errors = checker.review(write=False)
    assert "Conflicting safety flags: eprjphys_plan_run" in errors
    assert "Run python scripts/check_tool_contract.py --write and review the table." in errors
    assert doc.read_text(encoding="utf-8") == stale_content

    # When write=True and registry errors exist, doc drift is still reported without writing disk.
    _, write_errors = checker.review(write=True)
    assert "Conflicting safety flags: eprjphys_plan_run" in write_errors
    assert "Run python scripts/check_tool_contract.py --write and review the table." in write_errors
    assert doc.read_text(encoding="utf-8") == stale_content


@pytest.mark.integration
def test_schema_projection_keeps_validation_and_every_public_description():
    app = create_mcp_server(enable_unsafe=True)
    for tool in app.catalog.all_tools:
        public = tool.to_mcp_tool().input_schema
        documented = tool.input_schema
        assert public == documented, tool.name
        for obj in (public, *public.get("$defs", {}).values()):
            assert all(p.get("description") for p in obj.get("properties", {}).values())
        Draft202012Validator.check_schema(public)
        if tool.output_schema is not None:
            Draft202012Validator.check_schema(tool.output_schema)
            assert "ArtifactSpillEnvelope" not in json.dumps(tool.output_schema)


@pytest.mark.integration
def test_board_source_choices_match_handler_modes():
    catalog = create_mcp_server(enable_unsafe=True).catalog

    def validator(name):
        return Draft202012Validator(catalog.get("eprjphys_" + name).input_schema)

    for name in ("board_inspect", "board_readiness", "power_solve", "signal_impedance"):
        check = validator(name)
        for invalid in ({}, {"board_ref": None}, {"board_path": "  ", "board_token": ""}):
            assert not check.is_valid(invalid)
        for key in ("board_path", "board_ref", "board_token"):
            check.validate({key: "saved"})
        check.validate({"board_path": "project", "board_ref": "c_example"})

    for name, args in (
        ("board_validate", {"list_stackup_presets": True}),
        ("board_validate", {"target_client_id": "panel"}),
        ("board_validate", {"target_document_uuid": "document"}),
        ("signal_impedance", {"calc_width_mm": 0.2}),
        ("signal_impedance", {"solve_width": True}),
        ("intent_draft", {"netlist_path": "project.json"}),
        ("intent_read", {"intent_path": "intent.yaml"}),
        ("patch_propose", {"patch_ref": "p_example"}),
        ("patch_preview", {"patch_refs": ["p_example"]}),
        ("ci_run", {"manifest_path": "project.yaml"}),
        ("ci_collision", {"obj_path": "board.obj"}),
    ):
        validator(name).validate(args)
    assert not validator("board_validate").is_valid({"list_stackup_presets": False})
    assert not validator("signal_impedance").is_valid({"solve_width": False})


@pytest.mark.integration
def test_inspect_directory_layout_and_local_groups():
    tool = create_mcp_server().catalog.get("eprjphys_board_inspect")
    schema = tool.input_schema
    check = Draft202012Validator(schema)
    assert (
        "ccw_deg" in schema["$defs"]["NeighborhoodMoveSpec"]["properties"]["pose_mm"]["description"]
    )
    source = {"board_ref": "c_example"}
    local = {
        "pairs": [{"from_pad": "C1.1", "to_pad": "U1.1"}],
        "moves": [{"refdes": "C1", "dx_mm": 1}],
    }
    box = {"bbox_mm": [0, 0, 10, 10]}
    for view in schema["properties"]["view"]["enum"]:
        payload = {**source, "view": view}
        if view == "features":
            assert not check.is_valid(payload)
            payload.update(box)
        check.validate(payload)
        tool.request_model.model_validate(payload)
        for key, value in local.items():
            mixed = {**payload, key: value}
            if view is None:
                check.validate(mixed)
            else:
                assert not check.is_valid(mixed)
                with pytest.raises(ValidationError, match="omitting view"):
                    tool.request_model.model_validate(mixed)
    for bad in (
        {**local, "nets": ["VCC"]},
        {"view": "pads", "tile_mm": 2},
        {"view": "layout", "offset": 0},
        {"include_feature_counts": True},
        {"kinds": ["pad"]},
    ):
        assert not check.is_valid({**source, **bad})
        with pytest.raises(ValidationError):
            tool.request_model.model_validate({**source, **bad})
    for args in (
        local,
        {"view": "pads", "include_feature_counts": False},
        {"refs": ["U1"]},
        {"pad_names": ["U1.1"]},
        {"kinds": ["pad"], **box},
        {"include_feature_counts": True, **box},
        {"view": "layout", "refs": ["U1"]},
    ):
        check.validate({**source, **args})
        tool.request_model.model_validate({**source, **args})


@pytest.mark.integration
@pytest.mark.anyio
async def test_board_input_errors_precede_io_and_offer_recovery():
    async with open_mcp_session() as (session, _):
        name = "eprjphys_board_inspect"
        result = await session.call_tool(name, {"board_path": "  ", "board_ref": None})
        assert result.is_error
        data = result.structured_content
        assert data["error_code"] == "INVALID_ARGUMENT"
        assert data["details"]["source_fields"] == ["board_path", "board_ref", "board_token"]
        assert "board_path" in data["recovery_hints"][0]
        result = await session.call_tool(
            name,
            {"view": "pads", "board_ref": "c_missing", "moves": [{"refdes": "U1", "dx_mm": 2}]},
        )
        assert result.is_error and "omitting view" in result.structured_content["message"]


@pytest.mark.integration
def test_spills_and_strict_schemas_keep_refs_and_original_constraints():
    class Detail(BaseModel):
        count: int = Field(gt=0)

    class Closed(BaseModel):
        model_config = ConfigDict(extra="forbid")
        child: Detail

    schema = build_tool_output_schema(Closed)
    assert schema is not None and "$defs" in schema
    check = Draft202012Validator(schema)
    assert check.is_valid({"child": {"count": 1}})
    assert not check.is_valid({"child": {"count": 0}})
    assert not check.is_valid({"truncated": True})
    assert not check.is_valid({"child": {"count": 1}, "extra": True})
    runtime = McpRuntimeContext(max_inline_chars=512)
    original = {"ok": True, "board_ref": "c_example", "values": list(range(300))}
    result, _ = apply_payload_budget_guardrail(runtime, "test", original)
    envelope = result.structured_content
    assert envelope is not None and envelope["truncated"] is True
    assert envelope["board_ref"] == original["board_ref"]
    assert json.loads(result.content[0].text) == envelope
    check.validate(envelope)
    for tool in create_mcp_server(enable_unsafe=True).catalog.all_tools:
        if tool.output_schema:
            Draft202012Validator(tool.output_schema).validate(envelope)
    strict = build_tool_output_schema(Closed, allow_artifact_spill=False)
    assert strict is not None and not Draft202012Validator(strict).is_valid(envelope)


def test_nullable_union_keeps_literals_bounds_and_data_named_title():
    class Input(McpRequestModel):
        title: Literal["a", "b"] | None = None
        value: float | None = Field(None, gt=0)
        values: list[int] | None = None
        choice: int | str | None = None
        config: dict[str, str] = {"title": "unchanged"}

    schema = build_tool_input_schema(Input)
    assert schema["properties"]["config"]["default"] == {"title": "unchanged"}
    assert schema["properties"]["title"]["enum"] == ["a", "b", None]
    assert "anyOf" not in schema["properties"]["value"]
    validator = Draft202012Validator(schema)
    for good in ({}, {"title": None}, {"value": None}, {"values": [1]}, {"choice": "text"}):
        validator.validate(good)
    for bad in ({"title": "c"}, {"value": 0}, {"values": ["str"]}, {"choice": []}):
        assert not validator.is_valid(bad)
    with pytest.raises(ValidationError):
        Input(value=float("inf"))


@pytest.mark.integration
@pytest.mark.anyio
async def test_initial_and_static_wire_budgets_and_documented_resource():
    budgets = _checker().BUDGET_BYTES
    for dynamic in (False, True):
        async with open_mcp_session(dynamic_toolsets=dynamic, enable_unsafe=True) as (session, app):
            listing = await session.list_tools()
            assert isinstance(listing, types.ListToolsResult)
            by_name = {t.name: t for t in listing.tools}
            expected = DYNAMIC_DISCOVERY_TOOL_NAMES if dynamic else set(MCP_COMMANDS)
            assert set(by_name) == expected
            wire = listing.model_dump_json(by_alias=True, exclude_none=True)
            assert len(wire.encode("utf-8")) <= budgets["initial" if dynamic else "all"]
            name = "eprjphys_signal_return_study"
            schema = await session.read_resource(f"eprjphys://schemas/{name}/input")
            full = json.loads(schema.contents[0].text)
            assert full == app.catalog.get(name).input_schema
            assert full["$defs"]["LoopOptions"]["properties"]["joint_synthesis"]["description"]
            if dynamic:
                # The two compact enums cover the entire permitted catalog once.
                read = by_name["eprjphys_kit_read"].input_schema
                write = by_name["eprjphys_kit_write"].input_schema
                for adapter in (read, write):
                    Draft202012Validator.check_schema(adapter)
                read_names = set(read["properties"]["name"]["enum"])
                write_names = set(write["properties"]["name"]["enum"])
                assert read_names.isdisjoint(write_names)
                assert read_names | write_names == set(MCP_COMMANDS) - set(by_name)
                assert all(app.catalog.get(n).meta.annotations.read_only_hint for n in read_names)
                assert not any(app.catalog.get(n).meta.unsafe for n in read_names)

                reply = await session.call_tool("eprjphys_kit_read", {"name": name})
                assert not reply.is_error
                assert reply.structured_content["input_schema"] == full
            else:
                assert by_name[name].input_schema == app.catalog.get(name).catalog_schema


@pytest.mark.integration
@pytest.mark.anyio
async def test_profile_metadata_matches_actual_restrictions():
    async with open_mcp_session(profile="pcb-probes") as (session, _):
        for tool in (await session.list_tools()).tools:
            assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint
            assert not {"out_path", "target_client_id", "target_document_uuid"}.intersection(
                tool.input_schema["properties"]
            )
            doc = await session.read_resource(f"eprjphys://schemas/{tool.name}/input")
            assert json.loads(doc.contents[0].text) == tool.input_schema
        for name in ("eprjphys_unsafe_run_solver", "eprjphys_power_solve", "missing"):
            with pytest.raises(MCPError, match="not available"):
                await session.read_resource(f"eprjphys://schemas/{name}/input")


def test_router_rejects_cross_domain_names_and_misleading_aliases():
    router = DomainRouter("board")
    for name in ("eprjphys_vcs_log", "bad name", "__", "way_too_long_" + "x" * 64):
        with pytest.raises(ValueError):
            router.add_tool(name, lambda: {})
    router.add_tool("test-action", lambda: {})
    with pytest.raises(ValueError, match="Duplicate"):
        router.add_tool("test_action", lambda: {})


@pytest.mark.integration
def test_field_provenance_schema_typed_and_forward_compatible():
    from eprjphys.mcp.schemas.gate_inputs import FullIntent

    catalog = create_mcp_server(enable_unsafe=True).catalog
    for tool_name in (
        "eprjphys_workbench_transaction",
        "eprjphys_ci_run",
        "eprjphys_intent_update",
    ):
        schema = catalog.get(tool_name).input_schema
        assert "FieldProvenance" in schema.get("$defs", {}), tool_name
        Draft202012Validator.check_schema(schema)

    payload = {
        "rails": [
            {
                "net": "3V3",
                "field_provenance": {
                    "nominal_voltage_v": {
                        "value": 3.3,
                        "source": "datasheet_catalog",
                        "confidence": "high",
                        "basis": "AMS1117-3.3",
                        "future_tag": "v2",
                    },
                    "max_ir_drop_mv": {
                        "source": "power_tree_derived",
                        "basis": "2.5% of 3.3 V",
                    },
                },
            }
        ],
        "regulators": [
            {
                "refdes": "U1",
                "output_net": "3V3",
                "voltage_v": 3.3,
                "field_provenance": {
                    "input_range_v": {
                        "value": [4.5, 15.0],
                        "source": "datasheet_catalog",
                        "confidence": "high",
                    },
                    "dc_accuracy_pct_or_v": {"value": "1.5%", "source": "datasheet_catalog"},
                },
            }
        ],
    }
    validated = FullIntent.model_validate(payload)
    dumped = validated.model_dump(mode="json", exclude_none=True)
    assert dumped["rails"][0]["field_provenance"]["nominal_voltage_v"]["future_tag"] == "v2"
    assert dumped["regulators"][0]["field_provenance"]["input_range_v"]["value"] == [4.5, 15.0]
    Draft202012Validator(catalog.get("eprjphys_intent_update").input_schema).validate(
        {"board_path": "board.epro2", "output_yaml": "power-intent.yaml", "intent": payload}
    )
    with pytest.raises(ValidationError):
        FullIntent.model_validate(
            {"rails": [{"net": "3V3", "field_provenance": {"v": {"value": float("nan")}}}]}
        )


def test_wire_budget_headroom_and_packaged_skills_clean_contract():
    import re

    from eprjphys.cli.main import build_parser

    checker = _checker()
    assert checker.BUDGET_BYTES["all"] == 400_000
    assert checker.BUDGET_BYTES["initial"] == 11_000
    report, errors = checker.review()
    assert errors == []
    assert {"eprjphys_board_layout_audit", "eprjphys_board_ampacity"} <= set(MCP_COMMANDS)
    # Enforce the 400,000 B protocol budget across all registered tools.
    assert report["bytes"]["all"] <= checker.BUDGET_BYTES["all"], report["bytes"]

    # Collect every valid --flag across the real CLI parser tree.
    parser = build_parser()
    all_cli_flags: set[str] = {"--help", "--version"}
    subcmd_flags: dict[str, set[str]] = {}

    def _walk(p, prefix=()):
        flags: set[str] = set()
        for action in p._actions:  # noqa: SLF001
            for opt in action.option_strings:
                if opt.startswith("--"):
                    flags.add(opt)
                    all_cli_flags.add(opt)
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict):
                for sub_name, sub_parser in choices.items():
                    _walk(sub_parser, (*prefix, sub_name))
        if prefix:
            subcmd_flags[" ".join(prefix)] = flags

    _walk(parser)
    external_tool_flags = {"--python", "--id", "--bin", "--with", "--write", "--tokens"}

    leak_rx = re.compile(
        r"deeppcb|(?<![a-zA-Z0-9_-])phys(?![a-zA-Z0-9_-])|pcb\s*gym|--record\b|"
        r"交卷|作答|原题",
        re.IGNORECASE,
    )
    flag_rx = re.compile(r"(?<![a-zA-Z0-9_-])(--[a-z][a-z0-9-]+)(?![a-zA-Z0-9_-])")
    skills_dir = ROOT / "skills" / "eprjphys"
    skill_files = sorted(p for p in skills_dir.rglob("*") if p.is_file())
    assert skill_files

    for md_path in skill_files:
        text = md_path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            leak = leak_rx.search(line)
            assert leak is None, (
                f"Internal benchmark leak or hallucinated flag {leak.group(0)!r} "
                f"in {md_path.relative_to(ROOT)}:{line_no}"
            )
            for flag in flag_rx.findall(line):
                assert flag in all_cli_flags or flag in external_tool_flags, (
                    f"Unknown CLI flag {flag!r} in {md_path.relative_to(ROOT)}:{line_no}"
                )
                if "layout-audit" in line and "timing" not in line:
                    assert flag != "--compare", (
                        f"Misused --compare on layout-audit in "
                        f"{md_path.relative_to(ROOT)}:{line_no}"
                    )


def test_review_doc_sync_catches_missing_mcp_tool(tmp_path, monkeypatch):
    checker = _checker()
    catalog = tmp_path / "feature-catalog.md"
    catalog.write_text(
        checker.FEATURE_CATALOG.read_text("utf-8").replace("eprjphys_power_ac_loss", "removed_tool"),
        encoding="utf-8",
    )
    monkeypatch.setattr(checker, "FEATURE_CATALOG", catalog)

    errors = checker.review_doc_sync()
    assert any("eprjphys_power_ac_loss" in err for err in errors), errors


def test_review_doc_sync_catches_stale_counts_in_guides(tmp_path, monkeypatch):
    checker = _checker()
    guide_attrs = (
        ("FEATURE_CATALOG", "102", "92"),
        ("MCP_INTEGRATION_GUIDE", "102", "92"),
        ("AGENT_MCP_ARCHITECTURE_GUIDE", "102", "92"),
        ("CLI_REFERENCE_GUIDE", "102", "92"),
    )
    for attr, current, stale in guide_attrs:
        src = getattr(checker, attr)
        copy = tmp_path / f"{attr.lower()}.md"
        copy.write_text(src.read_text("utf-8").replace(current, stale, 1), encoding="utf-8")
        with monkeypatch.context() as mp:
            mp.setattr(checker, attr, copy)
            errors = checker.review_doc_sync()
            assert any(copy.name in err and stale in err for err in errors), (attr, errors)


def test_review_references_ignores_export_filenames_and_catches_unknown_tools(tmp_path):
    checker = _checker()
    doc = tmp_path / "guide.md"
    doc.write_text(
        "\n".join(
            [
                "Exported `eprjphys_qor_trends.csv` and `eprjphys_gnd_return_curves.csv`.",
                "Run eprjphys_power_solve. Then inspect eprjphys_power_nonexistent.",
            ]
        ),
        encoding="utf-8",
    )
    issues = checker.review_references({"eprjphys_power_solve"}, pages=[doc])
    assert issues == ["guide.md:2 uses unknown tool eprjphys_power_nonexistent"]
