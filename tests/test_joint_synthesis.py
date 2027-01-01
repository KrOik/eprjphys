"""Physical, search, transactional and integration checks for joint budget synthesis."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.sparse import csc_matrix

from eprjphys.adapters.base import DrcReport
from eprjphys.adapters.lceda_cli import _build_patch_invoke_script
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.passive_fields import capacitor_fields
from eprjphys.core.telemetry import (
    TELEMETRY_SPOOL_FILENAME,
    get_telemetry_tracker,
    reset_default_tracker,
)
from eprjphys.core.watermark import extract_watermark, verify_structured_dict
from eprjphys.patching.gate import PatchGate
from eprjphys.patching.joint_candidates import CandidatePool
from eprjphys.patching.joint_synthesis import plan_joint_synthesis
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.field_operator import BranchResponse
from eprjphys.solvers.joint_fields import JointFields
from eprjphys.solvers.joint_impedance import TDK_FITS, series_model

pytestmark = pytest.mark.usefixtures("isolated_home")


rect = ((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0), (0.0, 0.0))


def coupon():
    return BoardGeometry(
        name="coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"VCC": NetInfo("VCC", is_power=True)},
        polygons=[CopperPolygon("VCC", layer, rect) for layer in ("Top", "Bot")],
        pads=[
            Pad("J1", "1", "VCC", "Top", 1.5, 5.5, 0.5, 0.5),
            Pad("U1", "1", "VCC", "Bot", 18.5, 2.5, 0.5, 0.5),
            Pad("U2", "1", "VCC", "Bot", 18.5, 8.5, 0.5, 0.5),
        ],
        outline=BoardOutline(rect),
        vias=[Via("VCC", 4.5, 4.5, 0.3, 0.6, "Top", "Bot")],
    )


def overlap():
    b = coupon()
    t = ("VCC", ["J1"], ["U1", "U2"], 3.3, 1.0)

    def lane(y):
        return CopperPolygon(
            "VCC", "Bot", ((0.0, y), (20.0, y), (20.0, y + 1.0), (0.0, y + 1.0), (0.0, y))
        )

    b.polygons = [b.polygons[0], lane(2.0), lane(8.0)]
    b.vias = [
        Via("VCC", 1.5, 2.5, 0.3, 0.6, "Top", "Bot"),
        Via("VCC", 2.5, 8.5, 0.3, 0.6, "Top", "Bot"),
    ]
    sites = [(17.5, 2.5), (16.5, 2.5), (17.5, 8.5), (16.5, 8.5)]
    cfg = {
        "budget": {"K": 2},
        "dx_mm": 1.0,
        "candidates": {"vias": [{"x_mm": x, "y_mm": y} for x, y in sites]},
    }
    return b, t, cfg


def box(x, y, xx, yy):
    return ((x, y), (xx, y), (xx, yy), (x, yy), (x, y))


def mixed():
    b = coupon()
    b.nets["GND"] = NetInfo("GND", is_ground=True)
    b.polygons = [
        CopperPolygon("VCC", "Top", box(0, 0, 5, 4)),
        CopperPolygon("VCC", "Top", box(8, 0, 20, 4)),
        CopperPolygon("VCC", "Bot", box(0, 0, 20, 4)),
        *[CopperPolygon("GND", layer, box(0, 5, 20, 10)) for layer in ("Top", "Bot")],
    ]
    b.traces = [TraceSegment("VCC", "Top", (4.5, 2.5), (8.5, 2.5), 0.2)]
    b.pads = [
        Pad("J1", "1", "VCC", "Top", 1.5, 2.5, 0.6, 0.6),
        Pad("U1", "1", "VCC", "Top", 18.5, 2.5, 0.6, 0.6),
        Pad("J1", "2", "GND", "Top", 1.5, 7.5, 0.6, 0.6),
        Pad("U1", "2", "GND", "Bot", 18.5, 7.5, 0.6, 0.6),
    ]
    b.vias = [
        Via("VCC", 3.5, 2.5, 0.3, 0.6, "Top", "Bot"),
        Via("GND", 3.5, 7.5, 0.3, 0.6, "Top", "Bot"),
    ]
    for ref, x, dnp in [("C1", 15.5, False), ("C2", 16.5, True)]:
        b.components.append(
            Component(ref, ref + "-id", "Top", x, 4.5, footprint="C0402", value="100nF", dnp=dnp)
        )
        b.pads.extend(
            [
                Pad(ref, "1", "VCC", "Top", x, 3.8, 0.4, 0.4),
                Pad(ref, "2", "GND", "Top", x, 5.2, 0.4, 0.4),
            ]
        )
    return b


def case():
    b = mixed()
    t = ("VCC", ["J1"], ["U1"], 3.3, 1.0)
    cfg = {
        "budget": {"K": 2, "M": 1, "W": 1},
        "dx_mm": 0.5,
        "include_return_dc": True,
        "candidates": {
            "vias": [dict(net="VCC", x_mm=14.5, y_mm=2.5), dict(net="GND", x_mm=14.5, y_mm=7.5)],
            "widths": [dict(trace_index=0, target_width_mm=0.4)],
            "mlcc": [dict(refdes="C2", mpn=list(TDK_FITS)[-1])],
        },
        "ac": {
            "frequencies_hz": [1e6, 17e6, 50e6],
            "reference_point": dict(layer="Top", x_mm=1.5, y_mm=7.5),
            "aggressors": [dict(layer="Bot", x_mm=18.5, y_mm=7.5)],
            "victims": [dict(layer="Top", x_mm=12.5, y_mm=7.5)],
        },
        "pdn": {"band_hz": [1e5, 2e7]},
    }
    cfg["targets"] = {
        "drop_mv": 4.95,
        "pdn_mask": [[1e5, 0.14], [2e7, 0.14]],
        "loop_mask": [[1e6, 0.9], [5e7, 0.9]],
        "transfer_mask": [[1e6, 0.48], [5e7, 0.48]],
    }
    return b, t, cfg


@pytest.mark.parametrize("is_ac", [False, True])
def test_bordered_currents_for_signed_duplicate_and_fixed_ports(is_ac):
    rng = np.random.default_rng(15)
    a = rng.normal(size=(13, 13))
    a = a @ a.T + np.eye(13)
    q = rng.normal(size=(13, 3))
    if is_ac:
        a = a + 1j * np.diag(np.arange(13))
        q = q.astype(complex)
    op = BranchResponse(csc_matrix(a), q)
    op.enable_sequential(1 << 16)
    u = np.array([0, 0, 1, 3, 0, 3])
    v = np.array([2, 2, -1, 7, 2, 7])
    d = np.array([0.02, -0.01, 0.3, 0.0, -0.002, 0.2]) * (1 + 0.2j if is_ac else 1.0)
    bias = rng.normal(size=(len(u), 3))
    for k in (1, 2, 4, 6, 3, 6):
        x, error = op.evaluate(u[:k], v[:k], d[:k], bias[:k])
        # Independently assemble and solve the changed full nodal system.
        incidence = (np.eye(14)[u[:k]] - np.eye(14)[v[:k]])[:, :13].T
        stamp = incidence @ np.diag(d[:k])
        direct = np.linalg.solve(a + stamp @ incidence.T, q - stamp @ bias[:k])
        np.testing.assert_allclose(x, direct, rtol=1e-10, atol=1e-12)
        assert error < 1e-10
    assert op.sequence.column_hits > 0 and op.sequence.extensions >= 3


def test_overlapping_top_two_lose_to_joint_without_enumeration():
    b, t, cfg = overlap()
    result = plan_joint_synthesis(b, t, {**cfg, "max_exact_sets": 0}).report
    assert result["search"]["swap_refinements"] >= 1
    assert not result["search"]["certified_optimum"]
    assert result["search"]["bordered_updates"] > 0
    baseline = result["baseline"]["drop_mv"]
    assert result["search"]["cached_copper_deltas"] == 0
    top = result["independent_top_k"]["after"]["drop_mv"]
    joint = result["after"]["drop_mv"]
    assert baseline > 5 and top > 4.7 and joint < 1.5
    assert joint < 0.35 * top
    assert result["used"] == dict(K=2, M=0, W=0)
    steps = result["steps"]
    assert len({p["params"]["y_mm"] for p in result["patches"]}) == 2
    assert sum(step["saved_mv"] for step in steps) == pytest.approx(baseline - joint)
    assert steps[1]["synergy_vs_singleton"] > 0.4
    currents = steps[-1]["current_redistribution"]["VCC"]
    assert len(currents) == 4 and sum(c["added"] for c in currents) == 1
    assert any(abs(c["delta_a"]) > 0.2 for c in currents if not c["added"])
    assert sum(c["after_a"] for c in currents) == pytest.approx(1.0, abs=1e-8)
    assert max(result["verification"]["max_absolute_errors"].values()) < 1e-7


@pytest.mark.parametrize(
    ("target", "size", "met"), [(6, 0, True), (4.9, 1, True), (1.5, 2, True), (0.01, 2, False)]
)
def test_goal_minimizes_cardinality_and_does_not_claim_infeasible_target(target, size, met):
    b, t, cfg = overlap()
    report = plan_joint_synthesis(b, t, {**cfg, "targets": {"drop_mv": target}}).report
    assert report["targets_met"] is met
    assert report["search"]["certified_minimum"] is met
    assert len(report["patches"]) == size


def test_joint_power_return_trace_and_dnp_vs_fresh_direct_and_sampled_masks(enable_trace_widening):
    b, t, cfg = case()
    original = deepcopy(b)
    plan = plan_joint_synthesis(b, t, {**cfg, "include_curves": True})
    r = plan.report
    assert b == original
    assert r["used"] == dict(K=2, W=1, M=1)
    assert r["targets_met"] and r["search"]["certified_minimum"]
    assert r["search"]["certified_optimum"] and not r["search"]["unsupported_sets"]
    assert r["baseline"]["drop_mv"] > 17 and r["after"]["drop_mv"] < 4.95
    for name in ("pdn", "loop", "transfer"):
        assert r["after"][name]["worst_ratio"] <= 1
        assert len(r["after"][name]["z_ohm"]) == len(r["after"][name]["frequencies_hz"])
    assert r["baseline"]["pdn"]["peak_ohm"] > r["after"]["pdn"]["peak_ohm"]
    assert r["baseline"]["pdn"]["local_peaks"] != r["after"]["pdn"]["local_peaks"]
    # A cheaper scalar result cannot hide worsened Z21.
    assert r["after"]["transfer"]["peak_ohm"] > r["baseline"]["transfer"]["peak_ohm"]
    assert any(x["added"] for s in r["steps"] for x in s["ac_peak_redistribution_per_amp"]["GND"])
    assert r["transaction"]["status"] == "dry_run"
    assert r["transaction"]["native_drc"] == "skipped"
    assert r["transaction"]["completed_stages"] == 4
    assert set(r["verification"]["max_absolute_errors"]) >= {
        "net_drop_mv",
        "barrel_a",
        "loop_ohm",
        "transfer_ohm",
        "pdn_ohm",
    }
    assert max(r["verification"]["max_absolute_errors"].values()) < 1e-7
    trial, summary = apply_patches_to_geometry(b, plan.patches)
    assert not summary.skipped_patches and b.components[1].dnp and not trial.components[1].dnp
    new = JointFields(trial, t, cfg, intent=plan.updated_intent())
    replacement = next(p for p in plan.patches if p.kind == PatchKind.FIT_MLCC)
    cap = new.caps["C2"]
    assert cap.capacitance_f == pytest.approx(replacement.params["effective_f"])
    assert cap.capacitance_f < replacement.params["nominal_f"]
    assert cap.esr_ohm == replacement.params["esr_ohm"]
    assert cap.esl_h == pytest.approx(replacement.params["esl_h"] + cap.mounting_esl_h, abs=1e-17)
    assert replacement.to_compact_dict()["params"]["esl_h"] > 0
    code, args = _build_patch_invoke_script(replacement)
    assert args["mpn"] == list(TDK_FITS)[-1] and args["id"] == "C2-id"
    assert "api.modify" in code and "rollbackCommandGroup" in code
    assert "pcb_PrimitiveVia" not in code and args["mpn"] not in code


def test_dnp_site_uses_physical_package_for_selection_and_replay():
    board, terminals, cfg = case()
    site = board.components[1]
    assert site.dnp and capacitor_fields(site).nominal is None
    pool = CandidatePool(JointFields(board, terminals, cfg), cfg)
    patch = next(c.patch for c in pool.items if c.slot == "M")
    assert patch.params["action"] == "populate"
    assert patch.params["package"] == "0402"
    for stale in (
        replace(site, footprint="", attributes={"MPN": patch.params["mpn"]}),
        replace(site, footprint_name="C0603"),
        replace(site, footprint="C0402/C0603"),
        replace(site, attributes={"Package": "0603"}),
    ):
        board.components[1] = stale
        with pytest.raises(ValueError, match="footprint_mismatch"):
            series_model(patch.params["mpn"], {}, stale, 3.3, 25)
        trial, summary = apply_patches_to_geometry(board, [patch])
        assert summary.skipped_patches == ((patch.patch_id, "stale_bom_site"),)
        assert trial.components[1] == stale


def test_bom_excludes_overrated_wrong_footprint_and_mutually_exclusive_parts():
    b, t, cfg = case()
    base = TDK_FITS[list(TDK_FITS)[0]]
    cfg["catalog"] = {"wrong": dict(base, package="0603"), "low": dict(base, rated_v=2.5)}
    cfg["candidates"]["mlcc"] = [dict(refdes="C2", mpn=n) for n in [*TDK_FITS, "wrong", "low"]]
    pool = CandidatePool(JointFields(b, t, cfg), cfg)
    assert pool.blocked["outside_rating"] == pool.blocked["footprint_mismatch"] == 1
    i, j = [i for i, c in enumerate(pool.items) if c.slot == "M"]
    assert i in pool.exclusions[j] and j in pool.exclusions[i]
    with pytest.raises(ValueError, match="bias"):
        series_model("missing", {"missing": dict(base, bias_curve=[])}, b.components[0], 3.3, 25)
    with pytest.raises(ValueError, match="positive"):
        series_model("nan", {"nan": dict(base, esl_h=np.nan)}, b.components[0], 3.3, 25)


def test_preflight_blocks_foreign_antipad_keepout_bad_landing_and_nearby_vias():
    b, t, cfg = overlap()
    b.stackup.insert(1, StackupLayer("Inner", 1, "copper", 35e-6))
    b.stackup[2] = replace(b.stackup[2], index=2)
    b.stackup[-1] = replace(b.stackup[-1], index=3)
    b.polygons.append(CopperPolygon("OTHER", "Inner", box(17.93, 2, 19, 3)))
    b.keepouts.append(KeepoutRegion("Top", box(16, 2, 17, 3)))
    cfg["candidates"]["vias"].extend([dict(x_mm=17.1, y_mm=8.5), dict(x_mm=9, y_mm=4)])
    pool = CandidatePool(JointFields(b, t, cfg), cfg)
    assert pool.blocked["hole_keepout_or_antipad"] == 1
    assert pool.blocked["foreign_copper_clearance:Inner"] == 1
    assert pool.blocked["unrouted_landing"] == 1
    assert len(pool.items) == 3
    assert 2 in pool.exclusions[0]


@pytest.mark.parametrize(
    "invalid",
    [
        {"budget": {"K": True}},
        {"budget": {"K": -1}},
        {"budget": {"W": 1.2}},
        {"targets": {"drop_mv": 0}},
        {"targets": {"loop_mask": [[2.0, 1.0], [1.0, 2.0]]}},
        {"targets": {"transfer_mask": [[1.0, np.nan]]}},
        {"targets": {"drop_mv_": 1}},
        {"apply": True},
        {"max_exact_sets": -1},
        {"include_curves": "yes"},
    ],
)
def test_invalid_options_do_not_silently_change_the_search(invalid):
    b, t, cfg = overlap()
    with pytest.raises(ValueError):
        plan_joint_synthesis(b, t, {**cfg, **invalid})


class DiskFixture:
    """Persist commands and reconstruct the readback from disk, not the optimizer's trial."""

    def __init__(self, board, plan, path, fail=False, omit=False):
        self.source = board
        self.by_id = {p.patch_id: p for p in plan.patches}
        self.path = path
        self.path.write_text("[]", encoding="utf-8")
        self.fail = fail
        self.omit = omit

    def ids(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def read(self):
        return apply_patches_to_geometry(self.source, [self.by_id[x] for x in self.ids()])[0]

    def run_drc(self):
        return DrcReport(passed=not self.ids() or not self.fail)

    def apply_patch(self, p):
        if not self.omit:
            self.path.write_text(json.dumps([*self.ids(), p.patch_id]), encoding="utf-8")

    def rollback_patch(self, p):
        ids = self.ids()
        assert ids.pop() == p.patch_id
        self.path.write_text(json.dumps(ids), encoding="utf-8")


@pytest.mark.parametrize("fail", [True, False])
def test_transaction_commits_or_rolls_back_the_entire_physical_batch(
    enable_trace_widening, tmp_path, fail
):
    b, t, cfg = case()
    plan = plan_joint_synthesis(b, t, cfg)
    disk = DiskFixture(b, plan, tmp_path / "journal.json", fail)
    gate = PatchGate(disk, target_id="fixture")
    result = plan.commit(gate, disk.read)
    assert result["native_readback"] == "pass"
    if fail:
        assert result["status"] == "rolled_back" and disk.read() == b
        assert result["native_drc"] == "fail"
    else:
        assert result["status"] == "committed" and result["native_drc"] == "pass"
        assert not disk.read().components[1].dnp and len(disk.ids()) == 4
        assert plan.commit(gate, disk.read)["status"] == "stale_snapshot"
        assert len(disk.ids()) == 4


def test_missing_readback_isolates_target_and_a_changed_plan_cannot_write(tmp_path):
    b, t, cfg = overlap()
    plan = plan_joint_synthesis(b, t, cfg)
    disk = DiskFixture(b, plan, tmp_path / "journal.json", omit=True)
    gate = PatchGate(disk, target_id="fixture")
    assert plan.commit(gate, disk.read)["status"] == "uncertain"
    assert gate.guard.is_isolated("fixture") and disk.ids() == []
    plan.patches[0].params["x_mm"] = 1000.0
    with pytest.raises(ValueError, match="changed"):
        plan.commit(gate, disk.read)


def test_model_label_cannot_turn_unrouted_pads_into_a_new_capacitor():
    b, t, cfg = case()
    # C2.1 remains on VCC in the netlist, but is in a physical void.
    j = next(i for i, p in enumerate(b.pads) if p.refdes == "C2" and p.net == "VCC")
    b.pads[j] = replace(b.pads[j], x_mm=7.5, y_mm=4.5)
    pool = CandidatePool(JointFields(b, t, cfg), cfg)
    assert not any(c.slot == "M" for c in pool.items)
    assert pool.blocked["no_routed_site"] == 1


@pytest.mark.integration
def test_stm32_joint_cli_mcp_http_and_blind_file_seal(
    enable_auto_watermark,
    enable_trace_widening, tmp_path: Path, capsys
):
    from conftest import McpSyncTestClient
    from eprjphys.cli.main import main as cli_main
    from eprjphys.demo import demo_board_bytes
    from eprjphys.pipeline import load_board
    from eprjphys.solvers.dc_ir_core import CachedDCIRModel
    from eprjphys.solvers.mesh_25d import BoardDiscretization
    from helpers.board_builders import DEMO_BOARD
    from helpers.bridge_http import _http_json, _running_bridge

    ac = {
        "frequencies_hz": [1e6, 1e7, 3e7],
        "reference_point": {"layer": "Top Layer", "x_mm": 6.975, "y_mm": 14.63},
        "aggressors": [{"port_id": "a", "layer": "Top Layer", "x_mm": 29.78, "y_mm": 14.966}],
        "victims": [{"port_id": "v", "layer": "Top Layer", "x_mm": 22.709, "y_mm": 12.844}],
    }
    cfg = {
        "budget": {"K": 1, "W": 1, "M": 1},
        "auto_limit": 3,
        "ac": ac,
        "pdn": {"band_hz": [1e5, 3e7]},
    }
    config = {"net": "3V3", "dx_mm": 0.5, "joint_synthesis": cfg}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    output = tmp_path / "winner.json"
    assert (
        cli_main(
            [
                "power",
                "via-study",
                str(DEMO_BOARD),
                "--config",
                str(path),
                "--out-json",
                str(output),
            ]
        )
        == 0
    )
    cli = json.loads(capsys.readouterr().out)
    assert cli == json.loads(output.read_text(encoding="utf-8"))
    from _demo_board_helpers import find_decoupling_capacitors
    from conftest import assert_seal_valid

    assert_seal_valid(cli, expected_surface="cli")
    assert extract_watermark(output).mac_valid
    # Solve independently on the same board grid as the joint DC/AC model.
    board = load_board(DEMO_BOARD)
    dc = CachedDCIRModel.from_board(
        board, "3V3", source_refs=["LDO1"], sink_refs=["U1"], v_source=3.3,
        total_current_a=1.0, dx_mm=0.5, dy_mm=0.5, use_cut_cells=False,
        discretization=BoardDiscretization(board, 0.5), solver="spsolve",
    )
    baseline_mv = dc.solve_with_temperature(temp_c=25.0).max_ir_drop_v * 1000
    assert cli["baseline"]["drop_mv"] == pytest.approx(baseline_mv, rel=1e-7)
    assert cli["after"]["drop_mv"] <= cli["baseline"]["drop_mv"]
    assert cli["after"]["pdn"]["peak_ohm"] < cli["baseline"]["pdn"]["peak_ohm"]
    assert cli["after"]["loop"]["peak_ohm"] == pytest.approx(cli["baseline"]["loop"]["peak_ohm"])
    assert cli["after"]["transfer"]["peak_ohm"] == pytest.approx(
        cli["baseline"]["transfer"]["peak_ohm"]
    )
    assert cli["after"]["pdn"]["local_peaks"] != cli["baseline"]["pdn"]["local_peaks"]
    assert cli["candidate_kinds"]["add_stitching_via"] > 0
    assert sum(cli["used"].values()) >= 1
    assert cli["objective"] < cli["baseline_objective"]
    # The automatic pool includes copper edits which change a barrel contact.
    # The fixed-stencil solver cannot certify a winner over those unscored sets.
    search = cli["search"]
    assert search["shortlisted"]
    assert cli["transaction"]["status"] == "dry_run"
    assert max(cli["verification"]["max_absolute_errors"].values()) < 1e-7
    assert cli["patches"]
    if cli["used"].get("M", 0) > 0:
        decap_refs = {c.refdes for c in find_decoupling_capacitors(board, rail_net="3V3")}
        assert any(
            p["params"].get("refdes") in decap_refs and p["params"].get("mpn")
            for p in cli["patches"]
        )
    mcp = McpSyncTestClient().call_dict(
        "eprjphys_signal_return_study",
        {"board_path": str(DEMO_BOARD), "config": config, "response_detail": "full"},
    )
    assert_seal_valid(mcp, expected_surface="mcp")
    with _running_bridge() as base:
        st, inspected = _http_json(
            base + "/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=demo_board_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert st == 200 and inspected["ok"]
        st, http = _http_json(
            base + "/api/v1/study/return/preview",
            method="POST",
            body=json.dumps({"board_token": inspected["board_token"], **config}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert st == 200 and verify_structured_dict(http).surface == "ext_ui"
    for other in (mcp, http):
        assert other["ok"] and other["mode"] == "joint_synthesis"
        assert not other["study_cache_hit"] and not other["rebuild_required"]
        assert other["after"]["drop_mv"] == pytest.approx(cli["after"]["drop_mv"])
        assert json.loads(json.dumps(other["patches"])) == cli["patches"]


def test_joint_metrics_contain_no_design_identifiers_or_telemetry_when_disabled(monkeypatch):
    for key in ("EPRJPHYS_TELEMETRY", "DO_NOT_TRACK"):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    tracker = get_telemetry_tracker()
    monkeypatch.setattr(tracker, "_notify_worker_if_needed", lambda added: None)
    tracker.set_privacy(enabled=True)
    b, t, cfg = case()
    plan_joint_synthesis(b, t, cfg)
    with pytest.raises(ValueError):
        plan_joint_synthesis(b, t, {**cfg, "untrusted_path": str(Path("private-project.epro2"))})
    spool = tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME
    raw = spool.read_text(encoding="utf-8")
    for private in (
        "private-project",
        "coupon",
        "VCC",
        "C1005X5R1V155K050BC",
        "x_mm",
        "net_drop_mv",
        "pad_mm",
        "joint-k-",
    ):
        assert private not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert {e["event"] for e in events} >= {
        "solver.joint_synthesis",
        "solver.joint_transaction",
        "solver.joint_baseline",
        "solver.joint_search",
        "solver.joint_preflight",
        "solver.joint_verify",
    }
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    plan_joint_synthesis(b, t, cfg)
    assert raw == spool.read_text(encoding="utf-8")


def test_reader_exception_after_write_isolates_without_blind_undo(tmp_path):
    b, t, cfg = overlap()
    plan = plan_joint_synthesis(b, t, cfg)
    disk = DiskFixture(b, plan, tmp_path / "journal.json")
    gate = PatchGate(disk, target_id="dropped")

    def reader():
        if disk.ids():
            raise OSError("native readback unavailable")
        return disk.read()

    result = plan.commit(gate, reader)
    assert result["status"] == "uncertain"
    assert len(disk.ids()) == 1 and gate.guard.is_isolated("dropped")


def test_stitch_seeds_are_only_proposals_and_share_the_same_via_budget():
    b, t, cfg = case()
    original = deepcopy(b)
    del cfg["candidates"]["vias"]
    cfg.update(via_source="stitch", auto_limit=3, budget={"K": 1})
    cfg["targets"] = {"drop_mv": 16.3}
    report = plan_joint_synthesis(b, t, cfg).report
    assert b == original
    assert report["assumptions"]["via_source"] == "stitch"
    assert report["targets_met"] and report["candidate_count"] >= 2 and report["used"]["K"] == 1
    assert report["patches"][0]["net"] == "GND"
    assert report["transaction"]["completed_stages"] == 1
    assert {"pdn", "via_check"} <= set(report["transaction"]["invalidated_models"])
    assert report["verification"]["max_absolute_errors"]["ac_barrel_a_per_amp"] < 1e-7


def test_ac_range_uses_every_mask_corner_and_rejects_conflicts():
    b, t, cfg = case()
    ac = cfg["ac"]
    del ac["frequencies_hz"]
    ac.update(f_min_hz=1e6, f_max_hz=50e6, n_points=7)
    cfg["targets"]["loop_mask"] = [[1e6, 0.9], [2.11e6, 0.5], [50e6, 0.9]]
    cfg.update(budget={}, include_curves=True)
    report = plan_joint_synthesis(b, t, cfg).report
    freq = report["baseline"]["loop"]["frequencies_hz"]
    assert len(freq) == 8 and 2.11e6 in freq
    ac["frequency_hz"] = 2e6
    with pytest.raises(ValueError, match="not both"):
        plan_joint_synthesis(b, t, cfg)


@pytest.mark.node
def test_native_script_validates_live_material_and_rolls_back_failed_readback():
    """Exercise the actual offline adapter script against a synthetic command group."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Requires the same Node runtime as the extension precheck")
    b, t, cfg = case()
    patch = next(p for p in plan_joint_synthesis(b, t, cfg).patches if p.kind == PatchKind.FIT_MLCC)
    script, args = _build_patch_invoke_script(patch)
    # Inject only trusted static code, never design data. No editor or network.
    harness = (
        """const apply=async(__CLI__,eda)=>{\n"""
        + script
        + """
};
const assert = require('node:assert/strict');
const args=JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
async function run(mode) {
    const calls=[];
    let fields={otherProperty:{'Supplier Part':'Old','Other':'retain'}};
    const item={
        getState_Designator:()=>args.ref,
        getState_PrimitiveLock:()=>mode==='locked',
        getState_OtherProperty:()=>fields.otherProperty,
        getState_AddIntoBom:()=>fields.addIntoBom,
        getState_ManufacturerId:()=>mode==='drop'?'stale':fields.manufacturerId,
        getState_Manufacturer:()=>fields.manufacturer,
        getState_SupplierId:()=>fields.supplierId,
    };
    const eda={
        pcb_PrimitiveComponent:{
            get:async id => id===args.id ? item : null,
            modify:async (id,update)=>{
                assert.equal(id,args.id); fields=update;calls.push('modify');
            },
        },
        pcb_Document:{
            beginCommandGroup:async()=>{calls.push('begin');return {groupId:'g'}},
            commitCommandGroup:async id=>{assert.equal(id,'g');calls.push('commit')},
            rollbackCommandGroup:async id=>{assert.equal(id,'g');calls.push('undo')},
        }
    };
    if(mode==='pass'){
        const result=await apply({args},eda);
        assert.equal(result.primitiveId,args.id);
        assert.deepEqual(calls,['begin','modify','commit']);
        assert.equal(fields.otherProperty.Other,'retain');
        assert.equal(fields.otherProperty['Supplier Part'],'');
        assert.equal(fields.otherProperty.MPN,args.mpn);
        assert.equal(fields.otherProperty.DNP,'false');
    }else{
        await assert.rejects(apply({args},eda));
        assert.deepEqual(calls,mode==='drop'?['begin','modify','undo']:[]);
    }
}
Promise.all(['pass','drop','locked'].map(run)).catch(e=>{console.error(e);process.exitCode=1});
"""
    )
    subprocess.run([node, "-e", harness], input=json.dumps(args), text=True, check=True, timeout=20)


def _pad_via_board_and_patch(*, with_crossing_gnd: bool = False):
    from eprjphys.patching.models import AdditivePatch

    board = BoardGeometry(
        name="pad-via-check",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={
            "VCC": NetInfo("VCC", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
        },
        outline=BoardOutline(rect),
        pads=[Pad("U1", "1", "VCC", "Top", 4.0, 5.0, 0.6, 0.6)],
        traces=[
            TraceSegment("GND", "Top", (14.0, 2.0), (18.0, 2.0), 0.3),
        ],
    )
    if with_crossing_gnd:
        board.traces.append(TraceSegment("GND", "Top", (5.0, 3.0), (5.0, 7.0), 0.25))
    patch = AdditivePatch(
        patch_id="pad-via-1",
        kind=PatchKind.ADD_PAD_VIA,
        net="VCC",
        layer="Top->Bot",
        params={
            "x_mm": 6.0,
            "y_mm": 5.0,
            "pad_mm": 0.6,
            "drill_mm": 0.3,
            "start_layer": "Top",
            "end_layer": "Bot",
            "stub_layer": "Top",
            "stub_width_mm": 0.3,
            "stub_points_mm": [(4.0, 5.0), (6.0, 5.0)],
        },
    )
    return board, patch


def test_gap1a_verify_patch_clearance_rejects_pad_via_stub_crossing_foreign_trace():
    from eprjphys.patching.generator import PatchConstraints, verify_patch_clearance

    clear_board, patch = _pad_via_board_and_patch(with_crossing_gnd=False)
    assert verify_patch_clearance(clear_board, patch, PatchConstraints(clearance_mm=0.15)) == (
        True,
        "ok",
    )

    blocked_board, patch = _pad_via_board_and_patch(with_crossing_gnd=True)
    ok, reason = verify_patch_clearance(blocked_board, patch, PatchConstraints(clearance_mm=0.15))
    assert not ok
    assert "foreign_copper_clearance" in reason

    bad_stub = replace(patch, params={**patch.params, "stub_points_mm": None})
    assert verify_patch_clearance(clear_board, bad_stub, PatchConstraints(clearance_mm=0.15)) == (
        False,
        "invalid_stub",
    )


def test_gap1b_joint_transaction_rejects_dropped_or_mismatched_pad_via_stub():
    from eprjphys.patching.generator import PatchConstraints
    from eprjphys.patching.joint_transaction import transact

    board, patch = _pad_via_board_and_patch(with_crossing_gnd=False)

    class StubDropAdapter:
        def __init__(self, src: BoardGeometry, *, drop_stub: bool = False, wrong_width: bool = False):
            self.state = deepcopy(src)
            self.drop_stub = drop_stub
            self.wrong_width = wrong_width

        def run_drc(self):
            return DrcReport(passed=True)

        def apply_patch(self, p):
            if self.drop_stub:
                self.state.vias.append(
                    Via(
                        p.net,
                        p.params["x_mm"],
                        p.params["y_mm"],
                        p.params["drill_mm"],
                        p.params["pad_mm"],
                        p.params["start_layer"],
                        p.params["end_layer"],
                    )
                )
            else:
                self.state, _ = apply_patches_to_geometry(self.state, [p])
                if self.wrong_width:
                    self.state.traces[-1] = replace(self.state.traces[-1], width_mm=0.2)

        def rollback_patch(self, p):
            self.state = deepcopy(board)

    # Dropped stub must fail readback and never commit.
    drop_adapter = StubDropAdapter(board, drop_stub=True)
    drop_gate = PatchGate(drop_adapter, target_id="gap1b-drop")
    res_drop, _ = transact(
        board, [patch], PatchConstraints(), gate=drop_gate, read_board=lambda: deepcopy(drop_adapter.state)
    )
    assert res_drop["status"] != "committed"
    assert res_drop["native_readback"] != "pass"
    assert drop_gate.guard.is_isolated("gap1b-drop")

    # Wrong stub width must also fail readback.
    width_adapter = StubDropAdapter(board, wrong_width=True)
    width_gate = PatchGate(width_adapter, target_id="gap1b-width")
    res_width, _ = transact(
        board, [patch], PatchConstraints(), gate=width_gate, read_board=lambda: deepcopy(width_adapter.state)
    )
    assert res_width["status"] != "committed"
    assert res_width["native_readback"] != "pass"
    assert width_gate.guard.is_isolated("gap1b-width")

    # Complete via + stub write passes readback and commits cleanly.
    ok_adapter = StubDropAdapter(board)
    ok_gate = PatchGate(ok_adapter, target_id="gap1b-ok")
    res_ok, _ = transact(
        board, [patch], PatchConstraints(), gate=ok_gate, read_board=lambda: deepcopy(ok_adapter.state)
    )
    assert res_ok["status"] == "committed"
    assert res_ok["native_readback"] == "pass"


def test_gap2a_find_trace_index_rejects_distant_fallback_and_accepts_bounded_probe(
    enable_trace_widening,
):
    from eprjphys.patching.models import AdditivePatch
    from eprjphys.patching.virtual_apply import find_trace_index

    traces = [TraceSegment("VCC", "Top", (0.0, 0.0), (5.0, 0.0), 0.3)]
    assert (
        find_trace_index(
            traces, "VCC", "Top", {"start_mm": (120.0, 120.0), "end_mm": (125.0, 120.0)}
        )
        is None
    )
    assert find_trace_index(traces, "VCC", "Top", {"x_mm": 2.5, "y_mm": 0.1}) == 0
    assert find_trace_index(traces, "VCC", "Top", {"x_mm": 2.5, "y_mm": 1.0}) is None

    board = coupon()
    board.traces = list(traces)
    far_widen = AdditivePatch(
        "widen-far",
        PatchKind.WIDEN_TRACE,
        "VCC",
        "Top",
        {"start_mm": (120.0, 120.0), "end_mm": (125.0, 120.0), "target_width_mm": 0.6},
    )
    trial, summary = apply_patches_to_geometry(board, [far_widen])
    assert summary.skipped_patches == (("widen-far", "trace_not_found"),)
    assert trial.traces[0].width_mm == 0.3


def test_gap2b_apply_add_via_rejects_overlapping_foreign_via_and_checks_layer_span():
    from eprjphys.patching.models import AdditivePatch

    board = coupon()
    board.nets["GND"] = NetInfo("GND", is_ground=True)
    board.vias = [Via("GND", 5.0, 5.0, 0.3, 0.6, "Top", "Bot")]

    same_pos_foreign = AdditivePatch(
        "vcc-short",
        PatchKind.ADD_CURRENT_VIA,
        "VCC",
        "Top->Bot",
        {"x_mm": 5.0, "y_mm": 5.0, "pad_mm": 0.6, "drill_mm": 0.3},
    )
    overlap_foreign = AdditivePatch(
        "vcc-overlap",
        PatchKind.ADD_CURRENT_VIA,
        "VCC",
        "Top->Bot",
        {"x_mm": 5.4, "y_mm": 5.0, "pad_mm": 0.6, "drill_mm": 0.3},
    )
    same_net_dup = AdditivePatch(
        "gnd-dup",
        PatchKind.ADD_CURRENT_VIA,
        "GND",
        "Top->Bot",
        {"x_mm": 5.0, "y_mm": 5.0, "pad_mm": 0.6, "drill_mm": 0.3},
    )
    trial, summary = apply_patches_to_geometry(
        board, [same_pos_foreign, overlap_foreign, same_net_dup]
    )
    assert summary.skipped_patches == (
        ("vcc-short", "foreign_via_conflict"),
        ("vcc-overlap", "foreign_via_conflict"),
        ("gnd-dup", "duplicate_via"),
    )
    assert len(trial.vias) == 1

    # Disjoint blind/buried layer spans at the same XY do not physically overlap.
    board4 = BoardGeometry(
        name="4layer",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("In1", 1, "copper", 35e-6),
            StackupLayer("In2", 2, "copper", 35e-6),
            StackupLayer("Bot", 3, "copper", 35e-6),
        ],
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        outline=BoardOutline(rect),
        vias=[Via("GND", 5.0, 5.0, 0.2, 0.4, "Top", "In1")],
    )
    disjoint = AdditivePatch(
        "vcc-buried",
        PatchKind.ADD_CURRENT_VIA,
        "VCC",
        "In2->Bot",
        {
            "x_mm": 5.0,
            "y_mm": 5.0,
            "pad_mm": 0.4,
            "drill_mm": 0.2,
            "start_layer": "In2",
            "end_layer": "Bot",
        },
    )
    trial4, summary4 = apply_patches_to_geometry(board4, [disjoint])
    assert not summary4.skipped_patches
    assert len(trial4.vias) == 2


def test_gap3_rollback_and_commit_detect_non_target_collateral_tampering():
    from eprjphys.patching.generator import PatchConstraints
    from eprjphys.patching.joint_transaction import transact
    from eprjphys.patching.models import AdditivePatch

    board = BoardGeometry(
        name="collateral-check",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"VCC": NetInfo("VCC", is_power=True), "GND": NetInfo("GND", is_ground=True)},
        outline=BoardOutline(rect),
        traces=[TraceSegment("GND", "Top", (12.0, 2.0), (18.0, 2.0), 0.3)],
    )
    patch = AdditivePatch(
        "vcc-via",
        PatchKind.ADD_CURRENT_VIA,
        "VCC",
        "Top->Bot",
        {
            "x_mm": 5.0,
            "y_mm": 5.0,
            "pad_mm": 0.6,
            "drill_mm": 0.3,
            "start_layer": "Top",
            "end_layer": "Bot",
        },
    )

    class TamperingAdapter:
        def __init__(self, src: BoardGeometry, *, mode: str):
            self.src = deepcopy(src)
            self.state = deepcopy(src)
            self.mode = mode
            self.applied = False

        def run_drc(self):
            if self.mode == "rollback_tamper":
                # Baseline passes, post-apply fails to force rollback, post-rollback passes.
                return DrcReport(passed=not self.applied)
            return DrcReport(passed=True)

        def apply_patch(self, p):
            self.state, _ = apply_patches_to_geometry(self.state, [p])
            self.applied = True
            if self.mode == "commit_tamper":
                self.state.traces[0] = replace(self.state.traces[0], width_mm=0.99)

        def rollback_patch(self, p):
            self.state = deepcopy(self.src)
            self.applied = False
            if self.mode == "rollback_tamper":
                # Target via is removed, but an unrelated GND trace is silently corrupted.
                self.state.traces[0] = replace(self.state.traces[0], width_mm=0.99)

    rb_adapter = TamperingAdapter(board, mode="rollback_tamper")
    rb_gate = PatchGate(rb_adapter, target_id="gap3-rollback")
    res_rb, _ = transact(
        board, [patch], PatchConstraints(), gate=rb_gate, read_board=lambda: deepcopy(rb_adapter.state)
    )
    assert res_rb["status"] == "uncertain"
    assert rb_gate.guard.is_isolated("gap3-rollback")

    cm_adapter = TamperingAdapter(board, mode="commit_tamper")
    cm_gate = PatchGate(cm_adapter, target_id="gap3-commit")
    res_cm, _ = transact(
        board, [patch], PatchConstraints(), gate=cm_gate, read_board=lambda: deepcopy(cm_adapter.state)
    )
    assert res_cm["status"] == "uncertain"
    assert res_cm["native_readback"] == "fail"
    assert cm_gate.guard.is_isolated("gap3-commit")

