"""Read-only design trials via the same JSON-RPC surface an MCP client sees."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from _demo_board_helpers import find_decoupling_capacitors
from conftest import STANDARD_TOOL_NAMES, McpSyncTestClient, assert_seal_valid, parse_call_tool_dict
from eprjphys import pipeline
from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.demo import demo_board_path
from eprjphys.mcp import project_cache
from eprjphys.mcp.middleware import apply_payload_budget_guardrail
from eprjphys.patching.generator import PatchGenerationResult
from eprjphys.patching.joint_candidates import GeometryCandidates
from eprjphys.patching.joint_synthesis import plan_joint_synthesis
from eprjphys.services.board_service import compute_board_snapshot_fingerprint
from test_crowd_patching import coupon, propose
from test_joint_synthesis import case
from test_mcp_cli_integration import _write_mini_eprj3

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "eprjphys"

_CLIENT: McpSyncTestClient | None = None


MPN = "C1005X5R1V155K050BC"
MPN_0603 = "C1608X5R1V155K080AC"
MPN_0805 = "C2012X5R1V155K125AC"


def _demo_mlcc_catalog() -> dict[str, dict]:
    from eprjphys.solvers.joint_impedance import TDK_FITS

    base = TDK_FITS[MPN]
    return {
        MPN_0603: dict(base, package="0603"),
        MPN_0805: dict(base, package="0805"),
    }


def _demo_mlcc_sites() -> tuple[str, ...]:
    return tuple(c.refdes for c in find_decoupling_capacitors(rail_net="3V3"))


def _demo_mlcc_candidates() -> list[dict[str, str]]:
    return [
        {
            "refdes": c.refdes,
            "mpn": MPN_0805 if "0805" in (c.footprint or "") else MPN_0603,
        }
        for c in find_decoupling_capacitors(rail_net="3V3")
    ]


DEMO_WORKFLOW_FIXTURES = {
    "pcb-queries": {
        "view": "pads",
        "refs": ["C4"],
        "pad_names": ["U1.31", "U1.32"],
        "columns": ["pad", "net", "status"],
    },
    "pad-measurements": {
        "moves": [{"refdes": "C4", "rotate_deg": 90}],
        "pairs": [
            {"from_pad": "C4.1", "to_pad": "U1.32"},
            {"from_pad": "C4.2", "to_pad": "U1.31"},
        ],
    },
    "fixed-port-dc": {
        "sources": ["C4.1"],
        "sinks": [{"pad": "U1.32", "current_a": 0.01}],
        "dx_mm": 0.2,
        "check_dx_mm": 0.1,
    },
    "dc-ir-drop": {
        "board_ref": "<board_ref>",
        "net": "3V3",
        "dx_mm": 0.5,
        "skip_return_path": True,
        "limit": 10,
    },
    "decoupling-mlcc": {
        "board_ref": "<board_ref>",
        "config": {
            "net": "3V3",
            "dx_mm": 0.5,
            "joint_synthesis": {
                "budget": {"M": 1},
                "catalog": None,  # Populated dynamically in workflow_example()
                "candidates": {"mlcc": []},
                "pdn": {"band_hz": [100000, 30000000]},
                "weights": {"dc": 0, "pdn": 1, "antiresonance": 0},
                "include_singleton_summary": True,
            },
        },
    },
    "post-edit-review": {
        "before_board_path": "before.epro2",
        "after_board_path": "after.epro2",
        "net": "3V3",
        "current_a": 0.5,
        "dx_mm": 0.5,
        "expected_whatif_ref": "<result_ref>",
    },
    "joint-budget": {
        "board_ref": "<board_ref>",
        "config": {
            "net": "3V3",
            "dx_mm": 0.5,
            "joint_synthesis": {
                "budget": {"W": 2},
                "candidates": {
                    "widths": [
                        {"trace_index": 15, "target_width_mm": 0.33},
                        {"trace_index": 17, "target_width_mm": 0.675},
                    ]
                },
                "targets": {"drop_mv": 20.0},
                "include_singleton_summary": True,
            },
        },
    },
    "ground-return": {
        "board_ref": "<board_ref>",
        "config": {
            "gnd_net": "GND",
            "frequency_hz": 10000000,
            "dx_mm": 0.5,
            "reference_point": {"layer": "Bottom Layer", "x_mm": 10.0, "y_mm": 20.0},
            "aggressors": [{"port_id": "a", "layer": "Bottom Layer", "x_mm": 30.0, "y_mm": 20.0}],
            "victims": [{"port_id": "v", "layer": "Bottom Layer", "x_mm": 50.0, "y_mm": 20.0}],
        },
    },
}


def workflow_example(name):
    data = copy.deepcopy(DEMO_WORKFLOW_FIXTURES[name])
    if name == "decoupling-mlcc":
        js = data["config"]["joint_synthesis"]
        js["catalog"] = _demo_mlcc_catalog()
        js["candidates"]["mlcc"] = _demo_mlcc_candidates()
    return data


@pytest.fixture(autouse=True)
def _use_isolated_home(isolated_home):
    global _CLIENT
    project_cache.clear_projects()
    _CLIENT = McpSyncTestClient()
    board = Path(demo_board_path())
    inputs = (board, board.with_name("power-intent.yaml"))
    before = [hashlib.sha256(p.read_bytes()).digest() for p in inputs]
    yield
    project_cache.clear_projects()
    _CLIENT = None
    assert [hashlib.sha256(p.read_bytes()).digest() for p in inputs] == before


def client() -> McpSyncTestClient:
    assert _CLIENT is not None
    return _CLIENT


def call(tool, *, resolve_spill=True, **arguments):
    return client().call_dict("eprjphys_" + tool, arguments, resolve_spill=resolve_spill)


def demo_ref():
    return call("board_validate", board_path=str(demo_board_path()))["board_ref"]


COMMON = dict(net="3V3", dx_mm=0.5, skip_return_path=True, limit=20)


@pytest.mark.integration
@pytest.mark.watermark
@pytest.mark.usefixtures("enable_trace_widening")
def test_proposed_routes_replay_without_retyping_or_losing_geometry():
    proposal = call("patch_propose", board_ref=demo_ref(), **COMMON)
    improved = set()
    unchanged = set()
    for patch in proposal["patches"]:
        kind = patch["kind"]
        if kind not in ("shove_trace", "widen_trace"):
            continue
        assert patch["rationale"] and patch["trace_indices"]
        answer = call("patch_preview", patch_refs=[patch["patch_ref"]], **COMMON)
        assert answer["ok"], answer
        assert answer["complete"] and answer["mode"] == "virtual_preview"
        assert answer["applied_patch_ids"] == [patch["patch_id"]]
        assert answer["widened_traces_count"] >= 1
        assert answer["injected_vias_count"] == 0
        before, after = answer["before"]["max_drop_mv"], answer["after"]["max_drop_mv"]
        assert after <= before
        (improved if after < before else unchanged).add(kind)
        replay = answer["preview"]["patches"][0]
        assert replay["params"] == patch["params"]
        assert replay["kind"] == kind and replay["layer"] == patch["layer"]
        assert_seal_valid(answer, expected_surface="mcp")
    # At least one proposed route/widening patch improves the worst sink.
    assert improved and improved <= {"shove_trace", "widen_trace"}
    other_net = call("patch_preview", patch_refs=proposal["patch_refs"], net="GND")
    assert other_net["error_code"] == "HANDLE_CONFLICT" and not other_net["ok"]
    duplicate = call("patch_preview", patch_refs=proposal["patch_refs"][:1] * 2)
    assert duplicate["error_code"] == "INVALID_VALUE" and not duplicate["ok"]
    assert (
        call(
            "power_via_study",
            board_ref=proposal["board_ref"],
            board_path=str(ROOT / "nonexistent_other.epro2"),
            config={"net": "+5V"},
        )["error_code"]
        == "HANDLE_CONFLICT"
    )


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_board_and_patch_handles_pin_contents_even_with_identical_file_stats(tmp_path):
    path = _write_mini_eprj3(tmp_path / "before.eprj3")
    other = _write_mini_eprj3(tmp_path / "other.eprj3")
    args = dict(net="+3V3", source_refs=["J1"], sink_refs=["U1"], current_a=2.0, dx_mm=0.5)
    san1 = call("board_validate", board_path=str(path))
    san2 = call("board_validate", board_path=str(other))
    first = call("patch_propose", board_ref=san1["board_ref"], **args)
    second = call("patch_propose", board_ref=san2["board_ref"], **args)
    mixed = call("patch_preview", patch_refs=[first["patch_ref"], second["patch_ref"]])
    assert mixed["error_code"] == "HANDLE_CONFLICT" and not mixed["ok"]
    assert mixed["details"]["reason"] == "cross_board_reference"
    second_inputs = _file_hashes(other)
    cross = call("patch_preview", board_ref=second["board_ref"], patch_refs=[first["patch_ref"]])
    assert cross["error_code"] == "HANDLE_CONFLICT"
    assert (
        cross["details"]["reason"] == "cross_board_reference"
        and _file_hashes(other) == second_inputs
    )
    file = path / "PCB" / "board.epcb2"
    stat = file.stat()
    orig = file.read_bytes()
    changed = orig.replace(b'"width":60', b'"width":40')
    assert changed != orig and len(changed) == len(orig)
    file.write_bytes(changed)
    os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    stale = call("power_solve", board_ref=first["board_ref"])
    assert stale["error_code"] == "HANDLE_CONFLICT" and not stale["ok"]
    assert stale["details"]["reason"] == "stale_board_snapshot"
    fresh_san = call("board_validate", board_path=str(path))
    fresh = call("patch_propose", board_ref=fresh_san["board_ref"], **args)
    assert fresh["ok"] and fresh["board_ref"] != first["board_ref"]
    assert fresh["patch_ref"] != first["patch_ref"]
    check = call(
        "patch_compare", before_board_ref=second["board_ref"], after_board_path=str(path), **args
    )
    assert check["mode"] == "board_comparison" and check["delta"]["max_drop_mv"] > 0
    assert file.read_bytes() == changed


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_hotspots_and_explicit_edits_report_partial_and_blocked():
    ref = demo_ref()
    solved = call("power_solve", board_ref=ref, **COMMON)
    hotspots = solved["top_hotspots"]
    assert hotspots[0]["current_density_a_per_mm2"] == max(
        h["current_density_a_per_mm2"] for h in hotspots
    )
    # Select a feasible editable hotspot trace semantically.
    editable_by_idx = {
        t["trace_index"]: t for t in solved["editable_targets"] if "trace_index" in t
    }
    trace = next(
        h
        for h in hotspots
        if h.get("trace_index") in editable_by_idx and "widen_trace" in h["candidate_directions"]
    )
    target = editable_by_idx[trace["trace_index"]]
    target_w = target["trial_width_range_mm"][-1]
    assert 0 < trace["current_width_mm"] < target_w
    targets = [t["trace_index"] for t in solved["editable_targets"] if "trace_index" in t]
    assert len(targets) >= 2 and len(targets) == len(set(targets))
    assert solved["editable_targets"][0]["local_gradient_mv_per_mm"] > 0
    assert "widen_trace" in trace["candidate_directions"]
    edit = dict(kind="widen_trace", trace_index=trace["trace_index"], target_width_mm=target_w)
    bad = dict(kind="add_current_via", x_mm=0, y_mm=0)
    trial = call("patch_preview", board_ref=ref, candidate_patches=[edit, bad], **COMMON)
    assert trial["ok"] and not trial["complete"] and trial["status"] == "partial"
    assert trial["applied_patch_ids"] == ["candidate-0001"]
    assert trial["skipped_patches"] == [
        {"patch_id": "candidate-0002", "reason": "unrouted_landing", "index": 1}
    ]
    assert trial["whatif_status"] == "partial_applied" and trial["requested_count"] == 2
    blocked = call(
        "patch_preview",
        board_ref=ref,
        candidate_patches=[
            {**edit, "trace_index": 99999},
            {**edit, "target_width_mm": 0.1},
            {**bad, "net": "GND"},
        ],
        **COMMON,
    )
    assert not blocked["complete"] and blocked["status"] == "blocked"
    assert [p["reason"] for p in blocked["skipped_patches"]] == [
        "unknown_trace",
        "not_wider",
        "unmodelled_net",
    ]
    invalid = call(
        "patch_preview", board_ref=ref, candidate_patches=[{**edit, "routes_mm": []}], **COMMON
    )
    assert invalid["error_code"] == "INVALID_ARGUMENT"
    assert "candidate_patches.0.routes_mm" in invalid["message"]
    missing_mpn = {"kind": "fit_mlcc", "refdes": _demo_mlcc_sites()[0]}
    answer = call("patch_preview", board_ref=ref, candidate_patches=[missing_mpn], **COMMON)
    assert answer["whatif_status"] == "none_applied" and answer["skipped_patches_count"] == 1


def mlcc(**options):
    return dict(
        budget={"M": 1},
        catalog=_demo_mlcc_catalog(),
        candidates={"mlcc": _demo_mlcc_candidates()},
        weights=dict(dc=0, pdn=1, antiresonance=0),
        pdn={"band_hz": [1e5, 3e7]},
        include_singleton_summary=True,
        **options,
    )


@pytest.mark.integration
@pytest.mark.watermark
def test_joint_mcp_discovery_and_large_response_keeps_decision_and_evidence():
    schema = {t.name: t.input_schema for t in client().list_tools()}
    assert set(schema) == STANDARD_TOOL_NAMES
    assert {
        "eprjphys_workbench_sync",
        "eprjphys_ci_findings",
        "eprjphys_workbench_transaction",
        "eprjphys_signal_tradeoff",
        "eprjphys_signal_exposure",
        "eprjphys_board_hazards",
    } <= schema.keys()
    for key in (
        "eprjphys_board_inspect",
        "eprjphys_power_resistance",
        "eprjphys_patch_preview",
    ):
        assert {"board_path", "board_ref", "board_token"} <= schema[key]["properties"].keys()
    for tool in ("eprjphys_power_via_study", "eprjphys_signal_return_study"):
        props = schema[tool]["properties"]
        assert "intent_path" in props and "config" in props and "board_ref" in props
    cfg = dict(net="3V3", dx_mm=0.5, joint_synthesis=mlcc(include_curves=True))
    ref = demo_ref()
    ans = call("power_via_study", board_ref=ref, config=cfg, resolve_spill=False)
    assert ans["truncated"] and ans["artifact_id"].startswith("a_")
    assert ans["resource_uri"].startswith("eprjphys://artifacts/a_")
    assert len(json.dumps(ans, ensure_ascii=False, separators=(",", ":")).encode()) <= 24000
    z_slice = client().read_resource_json(f"{ans['resource_uri']}/slice/after/pdn/z_ohm")
    assert len(z_slice["value"]) >= 601
    full = client().read_resource_json(ans["resource_uri"])
    assert not full.get("truncated") and len(full["after"]["pdn"]["z_ohm"]) >= 601
    assert full["targets_met"] is None
    assert full["transaction"]["status"] == "dry_run"
    assert full["transaction"]["native_drc"] == full["transaction"]["native_readback"] == "skipped"
    assert full["verification"]["status"] == "passed" and not full["rebuild_required"]
    assert full["input_sources"]["current_a"] == "default" and full["current_a"] == 1.0
    assert full["used"]["M"] == 1 and full["patches"][0]["params"]["mpn"] in (MPN_0603, MPN_0805)
    assert full["review_required"] and "incomplete_mounting" in full["review_reasons"]
    site = next(
        x for x in full["evidence_summary"]["review_items"] if x["method"] == "package_only"
    )
    assert site["selected_in_winner"] and site["requires_engineering_review"]
    assert site["mounting_esl_nh"] == 0
    assert "mounting_package_only" in site["evidence_flags"]
    assert site["power_status"] == "outside_search"
    ranked = full["singleton_summaries"]
    sites = _demo_mlcc_sites()
    assert [r["rank"] for r in ranked] == list(range(1, len(sites) + 1))
    assert sorted(r["refdes"] for r in ranked) == sorted(sites)
    assert [r["objective"] for r in ranked] == sorted(r["objective"] for r in ranked)
    assert ranked[0]["refdes"] == site["refdes"] and ranked[0]["selected_in_winner"]
    coupled_runner = next(r for r in ranked if r["method"] == "coupled_copper")
    assert 0.5 < coupled_runner["mounting_esl_nh"] < 10.0
    assert ranked[-1]["degraded_metrics"]
    assert full["delta"]["pdn.peak_ohm"] < 0
    assert_seal_valid(full, expected_surface="mcp")


@pytest.mark.integration
def test_joint_explicit_inputs_override_intent_without_changing_model_source():
    ref = demo_ref()
    intent = str(Path(demo_board_path()).with_name("power-intent.yaml"))
    config = dict(net="3V3", dx_mm=0.5, joint_synthesis=mlcc())
    file = call("signal_return_study", board_ref=ref, intent_path=intent, config=config)
    assert file["input_sources"]["current_a"] == "intent_file" and file["current_a"] == 0.5
    top_from_intent = file["singleton_summaries"][0]["refdes"]
    overridden = call(
        "power_via_study", board_ref=ref, intent_path=intent, config={**config, "current_a": 1.0}
    )
    assert overridden["input_sources"]["current_a"] == "explicit" and overridden["current_a"] == 1
    assert overridden["input_sources"]["models"] == file["input_sources"]["models"]
    assert overridden["singleton_summaries"][0]["refdes"] == top_from_intent
    draft = call("power_via_study", board_ref=ref, config={**config, "current_a": 0.5})
    assert draft["singleton_summaries"]
    assert draft["input_sources"]["models"] != file["input_sources"]["models"]


@pytest.mark.integration
@pytest.mark.parametrize("family", ["strap", "mixed"])
@pytest.mark.usefixtures("enable_trace_widening")
def test_controlled_geometry_and_typed_handles_match_on_coupons(tmp_path, monkeypatch, family):
    if family == "strap":
        board = coupon("neck")
        edits = [dict(kind="add_copper_strap", layer="Top", x_mm=6, y_mm=3, target_width_mm=0.6)]
        patches = propose(board)
        net = "PWR"
    else:
        board, _, config = case()
        net = "VCC"
        edits = [
            dict(kind="add_current_via", **config["candidates"]["vias"][0]),
            dict(kind="widen_trace", **config["candidates"]["widths"][0]),
        ]
        builder = GeometryCandidates(board, net, "GND", [net])
        patches = PatchGenerationResult(
            patches=[builder.explicit(edit, f"test-{i}")[0].patch for i, edit in enumerate(edits)]
        )
    # Synthetic board and deterministic proposals, actual handle store, routing and DC re-solve.
    monkeypatch.setattr(pipeline, "load_board_cached", lambda *a, **kw: board)
    monkeypatch.setattr(pipeline, "generate_patches_for_bundle", lambda bundle: patches)
    opts = dict(
        net=net,
        current_a=1,
        voltage_v=3.3,
        source_refs=["J1"],
        sink_refs=["U1"],
        skip_return_path=True,
        dx_mm=0.2,
    )
    san = call("board_validate", board_path=str(tmp_path))
    proposal = call("patch_propose", board_ref=san["board_ref"], **opts)
    assert proposal["ok"], proposal
    via_handles = call("patch_preview", patch_refs=proposal["patch_refs"], **opts)
    direct = call("patch_preview", board_ref=proposal["board_ref"], candidate_patches=edits, **opts)
    for answer in (via_handles, direct):
        assert answer["ok"] and answer["complete"], answer
        assert answer["applied_patches_count"] == len(edits)
        assert answer["added_straps"] == (family == "strap")
        assert answer["injected_vias_count"] == (family == "mixed")
        assert answer["delta"]["max_drop_mv"] < 0
    assert direct["after"] == via_handles["after"]
    if family == "mixed":
        conflict = call(
            "patch_preview", board_ref=proposal["board_ref"], candidate_patches=edits * 2, **opts
        )
        assert conflict["status"] == "partial" and len(conflict["skipped_patches"]) == 2
        legacy = call(
            "patch_preview",
            board_ref=proposal["board_ref"],
            candidate_vias=[dict(x_mm=570.87 * 0.0254, y_mm=98.43 * 0.0254)],
            **opts,
        )
        assert legacy["ok"] and legacy["injected_vias_count"] == 1
        assert legacy["preview"]["legacy_vias_unchecked"] == 1
        board.components[0].attributes["MPN"] = "other"
        stale = call("board_validate", board_ref=san["board_ref"])
        assert stale["error_code"] == "HANDLE_CONFLICT" and not stale["ok"]


def _file_hashes(*inputs):
    return {
        file: hashlib.sha256(file.read_bytes()).digest()
        for p in inputs
        for file in ([p] if p.is_file() else p.rglob("*"))
        if file.is_file()
    }


def _two_revisions(folder, *, full_width=False):
    """Generate two independent input fixtures. Neither is an output of an MCP edit."""
    before = _write_mini_eprj3(folder / "before.eprj3")
    after = _write_mini_eprj3(folder / "after.eprj3")
    line = before / "PCB" / "board.epcb2"
    line.write_bytes(line.read_bytes().replace(b'"width":60', b'"width":40'))
    if not full_width:
        # Independent drawing in mil: protect the two 40 mil lands, flare from
        # 40 to 60 mil and keep a wide centre section. A single 60 mil LINE
        # has a different resistance and belongs in the mismatch test below.
        pcb = after / "PCB" / "board.epcb2"
        rows = [row for row in pcb.read_text("utf-8").splitlines() if '"id":"l1"' not in row]

        def append(kind, ticket, **params):
            head = dict(type=kind, ticket=ticket, id=f"power{ticket}")
            body = dict(netName="+3V3", layerId=1, **params)
            rows.append(f"{json.dumps(head)}||{json.dumps(body)}|")

        for i, (x, end, width) in enumerate([(100, 210, 40), (210, 890, 60), (890, 1000, 40)]):
            append("LINE", 90+i, startX=x, startY=300, endX=end, endY=300, width=width)
        edge = [(120, 20), (130, 20.74074), (140, 22.59259),
                (160, 27.40741), (170, 29.25926), (180, 30), (210, 30)]
        for i in range(2):
            perimeter = edge + [(x, -h) for x, h in reversed(edge)] + [edge[0]]
            xy = [(1100-x if i else x, 300+h) for x, h in perimeter]
            path = [*xy[0], "L", *(v for point in xy[1:] for v in point)]
            append("FILL", 93+i, fillStyle="SOLID", path=[path])
        pcb.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return before, after


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_full_width_edit_differs_from_pad_protected_prediction(tmp_path):
    before, after = _two_revisions(tmp_path, full_width=True)
    opts = dict(net="+3V3", source_refs=["J1"], sink_refs=["U1"], current_a=1.0,
                dx_mm=0.5, skip_return_path=True)
    trial = call("patch_preview", board_path=str(before), response_detail="full",
                 candidate_patches=[dict(trace_index=0, target_width_mm=1.524)], **opts)
    route = trial["preview"]["patches"][0]["params"]["routes_mm"][0]
    assert route["widths"] == [1.016, 1.524, 1.016] and len(route["chamfers"]) == 2
    actual = call("patch_compare", before_board_path=str(before), after_board_path=str(after),
                  expected_whatif_ref=trial["whatif_artifact_id"], **opts)
    delta = actual["prediction_vs_actual"]
    assert delta["actual_delta_drop_mv"] < delta["predicted_delta_drop_mv"] < 0
    assert delta["achievement_pct"] > 100


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_saved_revisions_compare_prediction_only_at_matching_conditions(tmp_path):
    before, after = _two_revisions(tmp_path)
    inputs = _file_hashes(before, after)
    paths = dict(before_board_path=str(before), after_board_path=str(after))
    kwargs = dict(
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=1.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    trial = call(
        "patch_preview",
        board_path=str(before),
        response_detail="full",
        candidate_patches=[
            {"trace_index": 0, "target_width_mm": 1.524},
        ],
        **kwargs,
    )
    assert (
        trial["complete"]
        and trial["whatif_artifact_id"]
        and not trial["board_modified_on_disk"]
    )
    ref = trial["whatif_artifact_id"]
    before_fp = compute_board_snapshot_fingerprint(before)
    expected = trial["delta"]["max_drop_mv"]
    assert expected < 0
    # The widened trace moved the net envelope by 0.254 mm, approximately
    # half a cell. Independently reproduce both solves on the original grid.
    from eprjphys.pipeline import load_board
    from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board

    lower = trial["trial_conditions"]["grid_lower_mm"]
    assert lower == pytest.approx([2.032, 7.112])
    aligned = []
    for path in (before, after):
        result = solve_dc_ir_from_board(
            load_board(path),
            "+3V3",
            source_refs=["J1"],
            sink_refs=["U1"],
            total_current_a=1,
            dx_mm=0.5,
            dy_mm=0.5,
            temp_c=25,
            bounds_mm=(lower[0] - 5, lower[1] - 10, 40, 20),
        )
        aligned.append(1000 * result.max_ir_drop_v)
    assert expected == pytest.approx(aligned[1] - aligned[0], abs=0.001)
    for tool, options in (("patch_compare", kwargs), ("board_diff", dict(dx_mm=0.5))):
        # Audit identities remain available with explicit full detail.
        actual = call(tool, **paths, expected_whatif_ref=ref, response_detail="full", **options)
        assert actual["ok"] and actual["evaluation_kind"] == "actual_board_recheck", actual
        assert actual["board_changed"] and actual["geometry_changed"] and not actual["bom_changed"]
        assert actual["before_board_fingerprint"] == before_fp
        assert actual["after_board_fingerprint"] != before_fp
        assert not actual["board_modified_on_disk"]
        comparison = actual["prediction_vs_actual"]
        assert comparison["predicted_delta_drop_mv"] == expected
        assert comparison["actual_delta_drop_mv"] == pytest.approx(expected, abs=0.001)
        assert comparison["deviation_mv"] == pytest.approx(0, abs=0.001)
        assert comparison["achievement_pct"] == pytest.approx(100.0, abs=0.05)
        repeated = call(
            tool, **paths, expected_delta={"net": "+3V3", "max_drop_mv": expected}, **options
        )
        assert (
            repeated["prediction_vs_actual"]["actual_delta_drop_mv"]
            == comparison["actual_delta_drop_mv"]
        )
        same = call(
            tool, **{**paths, "after_board_path": str(before)}, expected_whatif_ref=ref, **options
        )
        assert not same["board_changed"]
        assert "unchanged_board_snapshot" in same["prediction_vs_actual"]["comparison_warnings"]
        assert same["prediction_vs_actual"]["achievement_pct"] is None
    other = call("patch_compare", **paths, expected_whatif_ref=ref, **{**kwargs, "current_a": 2})
    assert "different_current_a" in other["prediction_vs_actual"]["comparison_warnings"]
    assert other["prediction_vs_actual"]["achievement_pct"] is None
    reversed_trial = call(
        "patch_compare",
        before_board_path=str(after),
        after_board_path=str(before),
        expected_whatif_ref=ref,
        **kwargs,
    )
    assert not reversed_trial["ok"] and "revision" in reversed_trial["message"]
    assert _file_hashes(before, after) == inputs


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_direct_mlcc_preview_reports_true_limits_and_per_item_rejections():
    from eprjphys.solvers.joint_impedance import TDK_FITS

    ref = demo_ref()
    model = TDK_FITS[MPN]
    # C3 is an 0805 package_only decoupling cap on 3V3; C1 is on +5V (not routed on 3V3).
    catalog = {
        **_demo_mlcc_catalog(),
        "wrong": dict(model, package="0402"),
        "low": dict(model, package="0805", rated_v=2.5),
    }
    cap = dict(kind="fit_mlcc", refdes="C3", mpn=MPN_0805)
    edits = [
        dict(cap, mpn="wrong"),
        dict(cap, mpn="low"),
        dict(cap, mpn="unknown"),
        dict(cap, refdes="C9999"),
        dict(cap, refdes="C1"),
        dict(kind="add_copper_strap", layer="Top Layer", x_mm=1, y_mm=1, target_width_mm=0.6),
        dict(trace_index=15, target_width_mm=2.0),
        dict(kind="shove_trace", trace_index=16, target_width_mm=1.0414),
        cap,
    ]
    trial = call(
        "patch_preview",
        board_ref=ref,
        **COMMON,
        catalog=catalog,
        pdn=dict(band_hz=[1e5, 3e7]),
        candidate_patches=edits,
    )
    assert trial["whatif_status"] == "partial_applied" and trial["requested_count"] == len(edits)
    assert [row["reason"] for row in trial["skipped_patches"]] == [
        "footprint_mismatch",
        "outside_rating",
        "missing_mlcc_model",
        "unknown_refdes",
        "no_routed_site",
        "no_clear_strap",
        "foreign_copper_clearance:Top Layer",
    ]
    assert 0.22 < trial["skipped_patches"][-1]["max_feasible_width_mm"] < 2.0
    assert trial["applied_patches_count"] == 2 and trial["injected_vias_count"] == 0
    assert [p["kind"] for p in trial["preview"]["patches"]] == ["shove_trace", "fit_mlcc"]
    assert trial["delta"]["max_drop_mv"] < 0
    pdn = trial["pdn_preview"]
    assert 0 < pdn["after"]["peak_ohm"] < pdn["before"]["peak_ohm"]
    assert "pdn.peak_ohm" in trial["improved_metrics"]
    assert pdn["after"]["capacitors"][0]["effective_f"] == pytest.approx(0.91725e-6)
    evidence = trial["evidence_summary"]
    assert evidence["evidence_levels"]["geometric_check"] == "partial"
    assert evidence["evidence_levels"]["native_eda_drc"] == "skipped"
    assert evidence["evidence_levels"]["hardware_measurement"] == "not_performed"
    pkg_cap = next(x for x in evidence["review_items"] if x["refdes"] == "C3")
    assert pkg_cap["mounting_esl_nh"] == 0 and pkg_cap["requires_engineering_review"]
    assert {"mounting_package_only", "power_fanout_outside_search"} <= set(
        pkg_cap["evidence_flags"]
    )


@pytest.mark.integration
def test_typed_ground_and_custom_vias_remain_on_their_declared_nets(tmp_path, monkeypatch):
    board, _, cfg = case()
    monkeypatch.setattr(pipeline, "load_board_cached", lambda *a, **kw: board)
    builder = GeometryCandidates(board, "VCC", "GND", ["VCC", "GND"])
    via = dict(kind="add_current_via", drill_mm=0.25, pad_mm=0.55, **cfg["candidates"]["vias"][0])
    ground = dict(kind="add_stitching_via", **cfg["candidates"]["vias"][1])
    patches = PatchGenerationResult(
        patches=[
            builder.explicit(dict(req, kind="add_current_via"), f"via-{n}")[0].patch
            for n, req in enumerate([via, ground])
        ]
    )
    monkeypatch.setattr(pipeline, "generate_patches_for_bundle", lambda bundle: patches)
    opts = dict(
        net="VCC",
        current_a=1,
        voltage_v=3.3,
        source_refs=["J1"],
        sink_refs=["U1"],
        include_loop_gnd=True,
        gnd_net="GND",
        skip_return_path=True,
        dx_mm=0.5,
    )
    proposed = call("patch_propose", board_path=str(tmp_path), **opts)
    assert proposed["ok"], proposed
    replay = call("patch_preview", patch_refs=proposed["patch_refs"], **opts)
    direct = call(
        "patch_preview",
        board_ref=proposed["board_ref"],
        candidate_patches=[
            via,
            ground,
            dict(via, x_mm=3.5),
            dict(via, drill_mm=0.05),
            dict(ground, net="VCC"),
        ],
        **opts,
    )
    assert replay["ok"] and direct["ok"] and replay["complete"], (replay, direct)
    assert replay["after"] == direct["after"]
    assert replay["injected_vias_count"] == direct["injected_vias_count"] == 2
    assert [v["net"] for v in replay["injected_vias"]] == ["VCC", "GND"]
    assert replay["injected_vias"][0]["drill_mm"] == 0.25
    assert [p["reason"] for p in direct["skipped_patches"]] == [
        "duplicate_via",
        "invalid_via_size",
        "unmodelled_net",
    ]
    assert replay["delta"]["max_drop_mv"] < 0
    thermal = call(
        "patch_preview",
        board_ref=proposed["board_ref"],
        candidate_patches=[dict(via, kind="add_thermal_via")],
        **opts,
    )
    assert thermal["preview"]["patches"][0]["kind"] == "add_thermal_via"
    assert thermal["applied_patches_count"] == 1
    assert len(board.vias) == 2


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_stm32_both_field_tools_match_independent_joint_and_report_tradeoff():
    board = load_board(demo_board_path())
    intent = draft_power_intent_from_board(board)
    ref = demo_ref()
    config = workflow_example("joint-budget")["config"]
    study = config["joint_synthesis"]
    study.pop("targets")
    study.update(
        ac={
            "frequencies_hz": [1e6, 1e7, 3e7],
            "reference_point": {"layer": "Bottom Layer", "x_mm": 10.0, "y_mm": 20.0},
            "aggressors": [{"port_id": "a", "layer": "Bottom Layer", "x_mm": 30.0, "y_mm": 20.0}],
            "victims": [{"port_id": "v", "layer": "Bottom Layer", "x_mm": 50.0, "y_mm": 20.0}],
        },
        pdn={"band_hz": [1e5, 3e7]},
        include_curves=True,
    )
    direct = plan_joint_synthesis(
        board,
        ("3V3", ["LDO1"], ["U1"], 3.3, 1.0),
        dict(study, dx_mm=0.5),
        intent=intent,
    ).report
    assert sorted(p["params"]["trace_index"] for p in direct["patches"]) == [15, 17]
    for tool in ("power_via_study", "signal_return_study"):
        answer = call(tool, board_ref=ref, config=config, response_detail="full")
        assert answer["ok"] and answer["used"]["W"] == 2
        assert answer["patches"] == json.loads(json.dumps(direct["patches"]))
        for stage in ("baseline", "after"):
            for metric in ("drop_mv", "loss_w"):
                assert answer[stage][metric] == pytest.approx(direct[stage][metric], rel=1e-10)
            for band in ("loop", "transfer", "pdn"):
                assert answer[stage][band]["peak_ohm"] == pytest.approx(
                    direct[stage][band]["peak_ohm"], rel=1e-10
                )
        assert "drop_mv" in answer["improved_metrics"]
        assert answer["evidence_summary"]["evidence_levels"]["same_model_rebuild"] == "pass"
    study.update(budget=dict(W=2, M=1, K=1), auto_limit=3, catalog=_demo_mlcc_catalog())
    study["candidates"]["mlcc"] = [dict(refdes="C3", mpn=MPN_0805)]
    spilled = call("signal_return_study", board_ref=ref, config=config, resolve_spill=False)
    assert spilled["truncated"] and spilled["full_char_count"] > 24000
    assert len(json.dumps(spilled, ensure_ascii=False, separators=(",", ":")).encode()) <= 24000
    full_study = client().read_resource_json(spilled["resource_uri"])
    recomputed = plan_joint_synthesis(
        board, ("3V3", ["LDO1"], ["U1"], 3.3, 1.0), dict(study, dx_mm=0.5), intent=intent,
    ).report
    assert full_study["used"] == recomputed["used"]
    assert full_study["used"]["W"] == 2
    assert full_study["patches"] == json.loads(json.dumps(recomputed["patches"]))
    assert len(full_study["patches"]) >= 2
    assert full_study["candidate_kinds"]["add_stitching_via"] > 0
    assert full_study["objective"] < full_study["baseline_objective"]
    # Give return-loop improvement priority to exercise the tradeoff explicitly.
    return_priority = plan_joint_synthesis(
        board, ("3V3", ["LDO1"], ["U1"], 3.3, 1.0),
        dict(study, dx_mm=0.5, weights={"transfer": 0}), intent=intent,
    ).report
    assert return_priority["objective"] <= return_priority["baseline_objective"]
    assert full_study["targets_met"] is None
    steps_slice = client().read_resource_json(f"{spilled['resource_uri']}/slice/steps")
    assert isinstance(steps_slice.get("value", steps_slice), (list, dict))
    assert full_study["verification"]["status"] == "passed"


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_joint_and_dc_solve_report_current_provenance_and_scale_linearly():
    ref = demo_ref()
    intent = str(Path(demo_board_path()).with_name("power-intent.yaml"))
    samples = []
    for amp, source, opts, override in (
        (1.0, "auto_inferred", {}, {}),
        (0.5, "intent_unconfirmed", {"intent_path": intent}, {}),
        (0.8, "explicit_override", {"intent_path": intent}, {"current_a": 0.8}),
    ):
        solve = call("power_solve", board_ref=ref, **COMMON, **opts, **override)
        config = workflow_example("joint-budget")["config"]
        joint = call("power_via_study", board_ref=ref, config={**config, **override}, **opts)
        for row in (solve, joint):
            assert row["ok"], row
            assert row["evidence_summary"]["parameter_sources"]["current_a"] == source
        assert solve["total_current_a"] == joint["current_a"] == amp
        assert joint["targets_met"] is True
        samples.append((solve["max_ir_drop_mv"] / amp, joint["baseline"]["drop_mv"] / amp))
    for dc, joint in samples[1:]:
        assert dc == pytest.approx(samples[0][0], abs=0.0015)
        assert joint == pytest.approx(samples[0][1], rel=1e-8)


@pytest.mark.usefixtures("enable_trace_widening")
def test_singleton_reporting_reuses_evaluations_and_keeps_original_order(monkeypatch):
    from eprjphys.patching.joint_search import Search
    from eprjphys.solvers.joint_fields import JointFields

    board, terminals, cfg = case()
    cfg["candidates"]["widths"].append(dict(trace_index=0, target_width_mm=0.1))
    cfg["candidates"]["mlcc"].append(dict(refdes="C2", mpn="test-part-without-model"))
    cfg["targets"]["drop_mv"] = 0.0001  # unattainable goal
    calls = []
    original = JointFields.evaluate
    searches = []
    solve = Search.solve

    def record(self, *args, **kwargs):
        calls.append((kwargs.get("curves"), kwargs.get("sharing")))
        return original(self, *args, **kwargs)

    def capture(self):
        searches.append(self)
        return solve(self)

    monkeypatch.setattr(JointFields, "evaluate", record)
    monkeypatch.setattr(Search, "solve", capture)
    enabled = plan_joint_synthesis(board, terminals, cfg).report
    first = calls.copy()
    calls.clear()
    disabled = plan_joint_synthesis(
        board, terminals, dict(cfg, include_singleton_summary=False)
    ).report
    assert calls == first and calls
    assert (
        enabled["patches"] == disabled["patches"] and enabled["objective"] == disabled["objective"]
    )
    assert not disabled["singleton_summaries"] and enabled["targets_met"] is False
    assert any(x["reason"] == "not_wider" for x in enabled["blocked_details"])
    missing = next(x for x in enabled["blocked_details"] if x["reason"] == "missing_mlcc_model")
    assert missing["input"] == cfg["candidates"]["mlcc"][1]
    assert enabled["blocked"]["missing_mlcc_model"] == 1
    assert any(row["kind"] == "fit_mlcc" for row in enabled["singleton_summaries"])
    search = searches[0]
    ranked = sorted(search.singleton_rows, key=lambda i: search.key((i,)))
    assert [row["patch_id"] for row in enabled["singleton_summaries"]] == [
        search.items[i].patch.patch_id for i in ranked
    ]
    assert all("z_ohm" not in row["after"] for row in enabled["singleton_summaries"])
    with pytest.raises(ValueError, match="singleton_top_n"):
        plan_joint_synthesis(board, terminals, dict(cfg, singleton_top_n=65))


def test_skill_location_and_packaged_workflows_match_the_repo(capsys):
    import tomllib

    from eprjphys.cli.main import main

    assert main(["kit", "info", "--skill-dir"]) == 0
    skill_dir = Path(capsys.readouterr().out.strip())
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = metadata["tool"]["hatch"]["build"]["targets"]["wheel"]
    files = [SKILL / "SKILL.md", SKILL / "tool-contract.md", *(SKILL / "workflows").glob("*.md")]
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        assert wheel["force-include"][rel] == f"eprjphys/{rel}"
        assert (skill_dir / path.relative_to(SKILL)).read_bytes() == path.read_bytes()


def test_skill_and_workflows_are_project_agnostic_and_cache_friendly():
    workflows = sorted((SKILL / "workflows").glob("*.md"))
    assert len(workflows) == 12
    forbidden_terms = (
        "随包",
        "示例板",
        "试件",
        "STM32",
        "before.epro2",
        "after.epro2",
        "report.json",
        "C1005X5R",
        "USBLC6",
        "C18",
        "C16",
        "C19",
        "C20",
        "C21",
        "C22",
        "U1.35",
        "U1.36",
        "U1.8",
        "U1.23",
        "USB1.1",
        "LDO1",
        "3V3",
        "VPORT",
        "VBUS",
    )
    required_headings = (
        "## 能力定位与工程意义",
        "## 调用方式与结构化字段",
        "## 指标参数与可信边界解读",
        "## 工程建议与适用条件",
    )
    for path in (SKILL / "SKILL.md", *workflows):
        text = path.read_text(encoding="utf-8")
        for term in forbidden_terms:
            assert term not in text, f"{path.name} contains forbidden project-bound term {term!r}"
        assert not re.search(r"```\s*(?:json|yaml)\b", text, re.IGNORECASE), (
            f"{path.name} embeds an example JSON/YAML code block"
        )
        assert not re.search(r"<[^>\n]+>", text), (
            f"{path.name} contains dynamic angle-bracket placeholder"
        )
    for path in workflows:
        text = path.read_text(encoding="utf-8")
        lines = {line.strip() for line in text.splitlines()}
        for heading in required_headings:
            assert heading in lines, f"{path.name} is missing required heading {heading!r}"


def test_agent_recommendations_using_only_stdio_and_the_published_skill(tmp_path):
    """The independent client only sees JSON-RPC, input paths and the installed-style Skill."""
    before, after = _two_revisions(tmp_path)
    demo = ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
    intent = demo.with_name("power-intent.yaml")
    original = _file_hashes(demo, intent, before, after)
    guide = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "(tool-contract.md)" in guide
    contract = (SKILL / "tool-contract.md").read_text(encoding="utf-8")
    workflows = list((SKILL / "workflows").glob("*.md"))
    assert {file.stem for file in workflows} == {
        "copper-neck-strap",
        "dc-ir-drop",
        "decoupling-mlcc",
        "fixed-port-dc",
        "ground-return",
        "joint-budget",
        "pad-measurements",
        "pcb-queries",
        "physical-review",
        "post-edit-review",
        "thermal",
        "workbench",
    }
    for file in workflows:
        assert f"workflows/{file.name}" in guide
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT / "src"),
        EPRJPHYS_HOME=str(tmp_path),
        EPRJPHYS_TELEMETRY="0",
        PYTHONUTF8="1",
        DO_NOT_TRACK="1",
    )
    with subprocess.Popen(
        [
            sys.executable, "-B", "-c",
            "import runpy; from eprjphys.patching import models; "
            "models.TRACE_WIDENING_ENABLED = True; "
            "runpy.run_module('eprjphys.mcp.server', run_name='__main__')",
            "--dynamic-toolsets", "false",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=tmp_path,
        env=env,
        text=True,
        encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        request_id = 0

        def request(method, **params):
            nonlocal request_id
            request_id += 1
            msg = dict(jsonrpc="2.0", method=method, params=params)
            if method != "notifications/initialized":
                msg["id"] = request_id
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if "id" in msg:
                timeout = threading.Timer(90, proc.stdin.close)
                timeout.start()
                try:
                    while True:
                        line = proc.stdout.readline()
                        assert line and not proc.stdin.closed, (method, params.get("name"))
                        response = json.loads(line)
                        if "id" in response:
                            break
                finally:
                    timeout.cancel()
                assert response["id"] == request_id and "error" not in response, response
                return response["result"]

        init = request(
            "initialize",
            protocolVersion="2024-11-05",
            capabilities={},
            clientInfo={"name": "skill-acceptance", "version": "1"},
        )
        request("notifications/initialized")
        assert (
            "read-only" in init["instructions"]
            and "eprjphys://artifacts/" in init["instructions"]
        )
        tools = {t["name"]: t for t in request("tools/list")["tools"]}
        assert set(tools) == STANDARD_TOOL_NAMES
        assert "eprjphys_workbench_peers" in tools
        for suffix in (
            "board_inspect",
            "power_resistance",
            "power_solve",
            "patch_propose",
            "patch_preview",
            "power_via_study",
            "signal_return_study",
            "patch_compare",
            "board_diff",
        ):
            name = "eprjphys_" + suffix
            assert name in contract and tools[name]["description"]
            properties = tools[name]["inputSchema"]["properties"]
            if suffix in {"patch_compare", "board_diff"}:
                assert {"before_board_ref", "after_board_ref"} <= properties.keys()
            else:
                assert "board_ref" in properties

        def ask(suffix, **args):
            name = "eprjphys_" + suffix
            assert args.keys() <= tools[name]["inputSchema"]["properties"].keys()
            reply = request("tools/call", name=name, arguments=args)
            data = reply.get("structuredContent") or json.loads(reply["content"][0]["text"])
            if data.get("truncated") is True and isinstance(data.get("resource_uri"), str):
                res_reply = request("resources/read", uri=data["resource_uri"])
                data = json.loads(res_reply["contents"][0]["text"])
            assert data["ok"] and not data.get("board_modified_on_disk"), data
            return data

        board = ask("board_validate", board_path=str(demo))
        board_ref = board["board_ref"]
        assert "board_fingerprint" not in board
        pads = ask("board_inspect", board_ref=board_ref, **workflow_example("pcb-queries"))
        assert pads["columns"] == ["pad", "net", "status"]
        assert [(r[0], r[1]) for r in pads["rows"]] == [
            ("C4.1", "3V3"),
            ("C4.2", "GND"),
            ("U1.31", "GND"),
            ("U1.32", "3V3"),
        ]
        ports = workflow_example("pad-measurements")
        geometry = ask("board_inspect", board_ref=board_ref, **ports)
        assert "preview" in geometry["summary"]
        fixed = ask("power_resistance", board_ref=board_ref, pairs=ports["pairs"], dx_mm=0.2)
        assert fixed["summary"]["solved"] == 2 and fixed["board_ref"] == board_ref
        refined = ask("power_resistance", board_ref=board_ref, **workflow_example("fixed-port-dc"))
        assert refined["summary"]["mesh_check"]["solved"] == 1
        assert refined["baseline"]["results"][0]["resistance_mohm"] == pytest.approx(
            fixed["baseline"]["results"][0]["resistance_mohm"]
        )
        ask("intent_read", board_ref=board_ref, net="3V3")
        opts = dict(workflow_example("dc-ir-drop"), board_ref=board_ref)
        solved = ask("power_solve", **opts)
        propose = ask("patch_propose", dry_run=True, **opts)
        assert propose["dry_run"] and not propose.get("applied")
        patch = next(p for p in propose["patches"] if p["kind"] == "shove_trace")
        trial = ask("patch_preview", patch_refs=[patch["patch_ref"]], **opts)
        assert trial["whatif_status"] == "all_applied"
        route = trial["preview"]["patches"][0]
        assert route["patch_id"] == patch["patch_id"]
        dc = dict(
            board=board["board_name"],
            conditions=trial["trial_conditions"],
            rationale=patch["rationale"],
            target=route["target_object"],
            route=route["params"]["routes_mm"],
            width_mm=route["params"]["target_width_mm"],
            drop_mv=trial["metrics_comparison"]["max_drop_mv"],
            limitations=trial["evidence_summary"],
        )
        assert dc["board"] == solved["board_name"]
        assert trial["board_fingerprint"] and not any(
            "board_fingerprint" in r for r in (solved, fixed, geometry)
        )
        assert dc["rationale"] and dc["width_mm"] > dc["target"]["original_width_mm"]
        # A shove can bend one segment while widening adjacent straight segments.
        assert dc["route"] == patch["params"]["routes_mm"]
        assert all(len(r["widths"]) == len(r["points"]) - 1 for r in dc["route"])
        assert all(len(r["points"]) >= 2 for r in dc["route"])
        assert dc["drop_mv"]["before"] == solved["max_ir_drop_mv"] > dc["drop_mv"]["after"]
        assert dc["limitations"]["evidence_levels"]["native_eda_drc"] == "skipped"

        cap_args = dict(workflow_example("decoupling-mlcc"), board_ref=board_ref)
        caps = ask("power_via_study", **cap_args)
        rows = caps.get("singleton_summaries") or caps["singleton_highlights"]
        winner = rows[0]
        alternate = next(r for r in rows if r["method"] == "coupled_copper")
        mlcc_card = dict(
            board=board["board_name"],
            rail=caps["net"],
            current_a=caps["current_a"],
            band_hz=cap_args["config"]["joint_synthesis"]["pdn"]["band_hz"],
            peak_ohm=caps["metrics_comparison"]["pdn.peak_ohm"],
            winner=winner,
            alternate=alternate,
            limitations=caps["evidence_summary"],
        )
        assert mlcc_card["peak_ohm"]["delta"] < 0 and winner["target"]["mpn"] in (MPN_0603, MPN_0805)
        assert winner["method"] == "package_only" and winner["requires_engineering_review"]
        assert (
            winner["mounting_esl_nh"] == 0.0 and "mounting_package_only" in winner["evidence_flags"]
        )
        assert alternate["method"] == "coupled_copper"
        assert 0.5 < alternate["mounting_esl_nh"] < 10.0
        assert caps["targets_met"] is None and caps["review_required"]

        revision = workflow_example("post-edit-review")
        check_opts = dict(
            net="+3V3",
            current_a=1.0,
            dx_mm=revision["dx_mm"],
            skip_return_path=True,
            source_refs=["J1"],
            sink_refs=["U1"],
        )
        earlier = ask("power_solve", board_path=str(before), **check_opts)
        target = earlier["editable_targets"][0]
        edit = dict(
            kind="widen_trace",
            trace_index=target["trace_index"],
            target_width_mm=target["trial_width_range_mm"][-1],
        )
        prediction = ask(
            "patch_preview", board_ref=earlier["board_ref"], candidate_patches=[edit], **check_opts
        )
        revision.update(
            **check_opts,
            before_board_path=str(before),
            after_board_path=str(after),
            expected_whatif_ref=prediction["whatif_artifact_id"],
        )
        checked = ask("patch_compare", **revision)
        contrast = ask(
            "board_diff",
            before_board_path=str(before),
            after_board_path=str(after),
            expected_whatif_ref=prediction["whatif_artifact_id"],
            dx_mm=check_opts["dx_mm"],
        )
        recheck = dict(
            geometry_changed=checked["geometry_changed"],
            bom_changed=checked["bom_changed"],
            board_changed=checked["board_changed"],
            action=edit,
            conditions=checked["trial_conditions"],
            drop_mv=checked["prediction_vs_actual"],
            limitations=checked["evidence_summary"],
            board_regressed=contrast["regressed"],
        )
        assert checked["evaluation_kind"] == contrast["evaluation_kind"] == "actual_board_recheck"
        assert recheck["board_changed"] and recheck["geometry_changed"]
        assert checked["before_board_fingerprint"] != checked["after_board_fingerprint"]
        assert recheck["drop_mv"]["achievement_pct"] == pytest.approx(100.0)
        assert recheck["limitations"]["evidence_levels"]["hardware_measurement"] == "not_performed"
        assert _file_hashes(demo, intent, before, after) == original
        (tmp_path / "recommendations.json").write_text(
            json.dumps(dict(dc=dc, mlcc=mlcc_card, recheck=recheck), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0


@pytest.mark.integration
@pytest.mark.watermark
def test_cli_http_and_mcp_honor_the_same_intent_and_study_conditions(tmp_path, monkeypatch, capsys):
    from eprjphys.cli.main import main
    from test_demo_board import _post, _running_bridge

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    board = Path(demo_board_path())
    intent = board.with_name("power-intent.yaml")
    cfg = workflow_example("joint-budget")["config"]
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(cfg), encoding="utf-8")
    inputs = _file_hashes(board, intent, config_file)
    with _running_bridge() as base:
        status, inspected = _post(base, "/api/v1/inspect", {"sample": "builtin"})
        assert status == 200, inspected
        token = inspected["board_token"]
        # The bridge initializes the local vault. Handles are scoped to that vault.
        ref = demo_ref()
        for domain, action, endpoint in (
            ("power", "via-study", "dc-via"),
            ("signal", "return-study", "return"),
        ):
            route = f"/api/v1/study/{endpoint}/preview"
            status, http = _post(base, route, dict(cfg, board_token=token))
            assert status == 200 and http["ok"], http
            mcp = call(
                domain + "_" + action.replace("-", "_"),
                board_ref=ref,
                config=dict(cfg, intent_path=str(intent)),
            )
            assert mcp.get("ok") and "baseline" in mcp, (domain, mcp)
            assert (
                main(
                    [
                        domain,
                        action,
                        str(board),
                        "--config",
                        str(config_file),
                        "--intent",
                        str(intent),
                    ]
                )
                == 0
            )
            cli = json.loads(capsys.readouterr().out)
            assert_seal_valid(cli, expected_surface="cli")
            for response in (http, cli, mcp):
                assert response["evaluation_kind"] == "virtual_prediction"
                assert response["current_a"] == 0.5
                assert (
                    response["evidence_summary"]["parameter_sources"]["current_a"]
                    == "intent_unconfirmed"
                )
                assert response["baseline"]["drop_mv"] == pytest.approx(mcp["baseline"]["drop_mv"])
                assert response["targets_met"] and response["patches"] == []
            plain = (
                dict(net="3V3", dx_mm=0.5)
                if domain == "power"
                else workflow_example("ground-return")["config"]
            )
            status, simple = _post(base, route, dict(plain, board_token=token))
            assert status == 200 and simple["ok"], simple
            assert simple["input_sources"]["intent"] == "intent_file"
            assert simple["evidence_summary"]["evaluation_kind"] == "virtual_prediction"
            assert simple["evidence_summary"]["evidence_levels"]["native_eda_drc"] == "skipped"
            if domain == "power":
                assert simple["trial_conditions"]["current_a"] == 0.5
                assert simple["baseline_drop_mv"] == pytest.approx(
                    http["baseline"]["drop_mv"], abs=0.0001
                )
            else:
                assert simple["trial_conditions"]["gnd_net"] == "GND"
                assert "current_a" not in simple["evidence_summary"]["parameter_sources"]
    assert _file_hashes(board, intent, config_file) == inputs


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_intent_temperature_distribution_precedence_and_source_snapshot(tmp_path):
    before, after = _two_revisions(tmp_path)
    file = tmp_path / "intent.yaml"
    file.write_text(
        """ambient_temp_c: 48.0
ground_nets: [GND]
stackup_preset: JLC021610
rails:
  - net: "+3V3"
    nominal_voltage_v: 3.3
    max_current_a: 0.5
    source_refs: [J1]
    load_refs: [U1]
    sink_currents: {U1: 0.5}
    confirmed: true
""",
        encoding="utf-8",
    )
    inputs = _file_hashes(before, after, file)
    args = dict(board_path=str(before), intent_path=str(file))
    solve = call("power_solve", **args, net="+3V3", skip_return_path=True, response_detail="full")
    assert solve["ok"], solve
    assert solve["trial_conditions"]["ambient_temp_c"] == 48
    assert solve["trial_conditions"]["stackup_preset"] == "JLC021610"
    assert solve["evidence_summary"]["parameter_sources"]["current_a"] == "intent_confirmed"
    assert solve["evidence_summary"]["parameter_sources"]["ambient_temp_c"] == "intent_confirmed"
    for extra in ({}, {"joint_synthesis": {"budget": {"W": 0}}}):
        config = dict(net="+3V3", current_a=0.8, intent_path="unused.yaml", **extra)
        response = call("power_via_study", **args, config=config)
        assert response["ok"], response
        assert response["trial_conditions"]["ambient_temp_c"] == 48
        assert response["trial_conditions"]["sink_currents"] == {"U1": 0.8}
        assert response["input_sources"]["load_split"] == "scaled_intent_currents"
        assert response["evidence_summary"]["parameter_sources"]["current_a"] == "explicit_override"
        explicit = call(
            "power_via_study",
            **args,
            config=dict(config, sink_weights={"U1": 1}, ambient_temp_c=40),
        )
        assert explicit["trial_conditions"]["sink_weights"] == {"U1": 1}
        assert explicit["trial_conditions"]["sink_currents"] is None
        assert (
            explicit["evidence_summary"]["parameter_sources"]["sink_distribution"]
            == "explicit_override"
        )
        assert explicit["trial_conditions"]["ambient_temp_c"] == 40
    request = dict(net="+3V3", current_a=0.8, skip_return_path=True)
    trial = call(
        "patch_preview",
        **args,
        **request,
        candidate_patches=[dict(trace_index=0, target_width_mm=1.524)],
    )
    assert trial["trial_conditions"]["sink_currents"] == {"U1": 0.8}
    actual = call(
        "patch_compare",
        before_board_path=str(before),
        after_board_path=str(after),
        intent_path=str(file),
        expected_whatif_ref=trial["whatif_artifact_id"],
        response_detail="full",
        **request,
    )
    assert (
        actual["ok"]
        and actual["before_board_fingerprint"] == compute_board_snapshot_fingerprint(before)
    ), actual
    assert actual["prediction_vs_actual"]["achievement_pct"] == pytest.approx(100.0)
    assert _file_hashes(before, after, file) == inputs


@pytest.mark.integration
def test_large_decision_keeps_failure_counts_and_can_recover_all_loads():
    refs = [f"Load-{i}" for i in range(1400)]
    payload = dict(
        ok=True,
        mode="virtual_preview",
        status="partial",
        review_required=True,
        whatif_status="partial_applied",
        requested_count=2,
        applied_patches_count=1,
        skipped_patches_count=1,
        skipped_patches=[{"patch_id": "b", "reason": "unrouted_landing"}],
        applied_patch_ids=["a"],
        complete=False,
        board_modified_on_disk=False,
        trial_conditions=dict(sink_refs=refs, sink_weights=dict.fromkeys(refs, 1)),
        evidence_summary=dict(
            review_items=[dict(patch_id="a", evidence_flags=["mounting_package_only"])]
        ),
    )

    def spill():
        res, art_id = apply_payload_budget_guardrail(
            client().runtime,
            "eprjphys_patch_preview",
            payload,
        )
        assert art_id is not None
        return parse_call_tool_dict(res)

    summary = spill()
    assert summary["truncated"] and summary["summary"]["status"] == "partial"
    skipped = client().read_resource_json(f"{summary['resource_uri']}/slice/skipped_patches")
    assert skipped["value"] == payload["skipped_patches"]
    last = client().read_resource_json(
        f"{summary['resource_uri']}/slice/trial_conditions/sink_refs/1399"
    )
    assert last["value"] == refs[-1]
    all_loads = client().read_resource_json(
        f"{summary['resource_uri']}/slice/trial_conditions/sink_refs"
    )
    assert len(all_loads["value"]) == len(refs)
    payload["evidence_summary"]["review_items"][0]["reason"] = "待复核" * 6000
    fallback = spill()
    assert (
        len(json.dumps(fallback, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        <= 24000
    )
    full_recovered = client().read_resource_json(fallback["resource_uri"])
    assert full_recovered["review_required"] and not full_recovered["complete"]
    assert (
        full_recovered["whatif_status"] == "partial_applied"
        and full_recovered["skipped_patches_count"] == 1
    )
    assert full_recovered["applied_patches_count"] == 1 and full_recovered["requested_count"] == 2
    ev_slice = client().read_resource_json(f"{fallback['resource_uri']}/slice/evidence_summary")
    assert ev_slice["review_items"][0]["patch_id"] == "a"


@pytest.mark.integration
def test_different_field_models_show_prediction_but_never_claim_achievement(tmp_path):
    a, b = _two_revisions(tmp_path)
    inputs = _file_hashes(a, b)
    args = dict(net="+3V3", source_refs=["J1"], sink_refs=["U1"], current_a=1.0, dx_mm=0.5)
    edits = {
        "joint_synthesis": {
            "budget": {"W": 1},
            "candidates": {"widths": [dict(trace_index=0, target_width_mm=1.524)]},
        }
    }
    for tool, config in (
        ("power_via_study", {}),
        ("power_via_study", edits),
        ("signal_return_study", edits),
    ):
        result = call(tool, board_path=str(a), config=dict(args, **config))
        assert result["ok"], result
        rec = client().runtime.artifacts.put(result, tool_name="eprjphys_" + tool)
        comparison = call(
            "patch_compare",
            before_board_path=str(a),
            after_board_path=str(b),
            expected_whatif_ref=rec.resource_uri,
            skip_return_path=True,
            **args,
        )
        assert comparison["ok"], comparison
        check = comparison["prediction_vs_actual"]
        assert check["prediction_source"] == result["mode"]
        assert check["predicted_delta_drop_mv"] == pytest.approx(-result["saved_mv"])
        assert "different_dc_solver" in check["comparison_warnings"]
        assert check["actual_delta_drop_mv"] < 0 and check["achievement_pct"] is None
    assert _file_hashes(a, b) == inputs


@pytest.mark.integration
def test_invalid_preview_missing_board_fails_at_rpc_preflight():
    raw = client().call_tool(
        "eprjphys_patch_preview",
        {"candidate_patches": [{"trace_index": 0, "target_width_mm": 1.5}]},
    )
    assert raw.is_error is True
    answer = parse_call_tool_dict(raw)
    assert not answer["ok"] and answer["error_code"] == "INVALID_ARGUMENT"


@pytest.mark.integration
@pytest.mark.usefixtures("enable_trace_widening")
def test_consistent_anchors_required_on_full_legacy_and_semantic_lines(tmp_path, monkeypatch):
    board, _, config = case()
    monkeypatch.setattr(pipeline, "load_board_cached", lambda *a, **kw: board)
    args = dict(
        board_path=str(tmp_path),
        net="VCC",
        current_a=1,
        voltage_v=3.3,
        source_refs=["J1"],
        sink_refs=["U1"],
        skip_return_path=True,
        dx_mm=0.5,
    )
    request = dict(kind="widen_trace", **config["candidates"]["widths"][0])
    trial = call("patch_preview", **args, candidate_patches=[request], include_pdn_preview=True)
    assert trial["whatif_status"] == "all_applied" and trial["pdn_preview"]["status"] == "evaluated"
    original = trial["preview"]["patches"][0]
    t = board.traces[0]
    ends = dict(
        kind="widen_trace",
        layer=t.layer,
        start_mm=t.end_mm,
        end_mm=t.start_mm,
        target_width_mm=request["target_width_mm"],
    )
    old = dict(
        kind="widen_trace",
        layer=t.layer,
        start_mil=[v / 0.0254 for v in t.start_mm],
        end_mil=[v / 0.0254 for v in t.end_mm],
        target_width_mil=request["target_width_mm"] / 0.0254,
    )
    from eprjphys.services.remedy_service import run_remedy_whatif

    # New calls use semantic endpoints. Existing compiled and mil records remain
    # supported by the underlying service, outside the public MCP contract.
    for answer in (
        call("patch_preview", **args, candidate_patches=[ends]),
        run_remedy_whatif(**args, candidate_patches=[original], runtime=client().runtime),
        run_remedy_whatif(**args, candidate_vias=[old], runtime=client().runtime),
    ):
        assert answer["complete"] and answer["widened_traces_count"] == 1, answer
        assert answer["after"] == trial["after"] and answer["injected_vias_count"] == 0
    for replay in (dict(candidate_patches=[original]), dict(candidate_vias=[old])):
        invalid = call("patch_preview", **args, **replay)
        assert invalid["error_code"]=="INVALID_ARGUMENT"
        assert "patch_refs" in invalid["details"]["validation_errors"][0]["message"]
    stale = json.loads(json.dumps(original))
    stale["patch_id"] = "outdated"
    stale["params"]["routes_mm"][0]["original"][4] -= 0.05
    mixed = dict(original, patch_id="contradiction", params=dict(original["params"], trace_index=1))
    bad_coord = dict(request, x_mm=False, y_mm=2)
    typo = dict(kind="add_current_via", **config["candidates"]["vias"][0], dril_mm=0.22)
    invalid = call("patch_preview", **args, candidate_patches=[bad_coord, typo, request])
    assert invalid["error_code"] == "INVALID_ARGUMENT"
    assert "candidate_patches.0.x_mm" in invalid["message"]
    assert "candidate_patches.1.dril_mm" in invalid["message"]
    answer = run_remedy_whatif(
        **args, candidate_patches=[stale, mixed, request], runtime=client().runtime
    )
    assert answer["whatif_status"] == "partial_applied" and answer["applied_patches_count"] == 1, (
        answer
    )
    assert [r["reason"] for r in answer["skipped_patches"]] == [
        "stale_trace_geometry",
        "stale_trace_geometry",
    ]
    duplicate = call(
        "patch_preview",
        **args,
        candidate_patches=[dict(request, patch_id="ident"), dict(request, patch_id="ident")],
    )
    assert (
        duplicate["error_code"] == "INVALID_VALUE"
        and "Duplicate patch ID" in duplicate["message"]
    )
    assert board.traces[0] == t


@pytest.mark.integration
def test_release_hotspots_keep_measurements_without_widening_candidates():
    ref = demo_ref()
    solved = call("power_solve", board_ref=ref, **COMMON)
    assert solved["top_hotspots"][0]["current_width_mm"] > 0
    for row in solved["top_hotspots"]:
        assert not {"widen_trace", "shove_trace"}.intersection(row.get("candidate_directions", []))
    assert not any("trial_width_range_mm" in t for t in solved.get("editable_targets", []))
    proposal = call("patch_propose", board_ref=ref, **COMMON)
    assert proposal["dry_run"]
    assert not any(p["kind"] in {"widen_trace", "shove_trace"} for p in proposal.get("patches", []))
    trial = call(
        "patch_preview", board_ref=ref, **COMMON,
        candidate_patches=[dict(kind="widen_trace", trace_index=172, target_width_mm=1.143)],
    )
    assert not trial.get("applied_patch_ids")
    assert trial["skipped_patches"][0]["reason"] == "unsupported_kind"
