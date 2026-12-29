from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers.board_studies import run_study
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.vcs.store import HardwareRepo


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    a = TraceSegment("ETH_P", "A", (0, 0), (14, 0), 0.2)
    return BoardGeometry(
        "fixture",
        stackup=[
            StackupLayer("A", 0, "copper", 35e-6),
            StackupLayer("fr", 1, "dielectric", 0.2e-3, permittivity=4),
            StackupLayer("B", 2, "copper", 35e-6),
        ],
        traces=[
            a,
            replace(a, net="ETH_N", start_mm=(0, 0.5), end_mm=(14, 0.5)),
            replace(a, net="DRIVER", start_mm=(1, -0.34), end_mm=(9, -0.34)),
            replace(a, net="OTHER", start_mm=(4, -2), end_mm=(4, -0.65)),
        ],
    )


def test_profile_reaches_solver_and_unmodeled_crossings_are_visible(sample):
    cfg = dict(nets=["ETH_P"], profile="usb2hs", refine=False)

    def scan(**overrides):
        return run_study(sample, PowerIntent(), "xtalk", {**cfg, **overrides})

    r = scan()
    assert r["segments"][0]["rise_ps"] == 500
    assert r["edges"]["DRIVER"]["source"] == "profile"
    assert scan(rise_ps=300)["max_next_pct"] > r["max_next_pct"]
    assert scan(min_overlap_mm=10)["count"] == 0
    assert scan(max_spacing_mm=0.1)["count"] == 0
    assert scan(v_aggressor_v=1)["segments"][0]["next_mv"] == pytest.approx(r["max_next_pct"] * 10)
    assert not any(t["aggressor"] == "ETH_N" and t["victim"] == "ETH_P" for t in r["segments"])
    with pytest.raises(ValueError):
        scan(profile="typo")
    out = run_study(
        sample,
        PowerIntent(),
        "exposure",
        dict(
            sources=["DRIVER"],
            source_edges_ps={"DRIVER": 70},
            threshold_pct=0,
            source_swings_mv={"DRIVER": 400},
        ),
    )
    assert {r["neighbor"] for r in out["proximity"]} >= {"OTHER", "ETH_P"}
    seg = out["segments"][0]
    assert seg["rise_ps"] == 70 and seg["mutual_pf"] > 0 and seg["mutual_nh"] > 0
    assert seg["next_mv"] == pytest.approx(4 * seg["next_pct"])
    assert all(t["victim"] != "OTHER" for t in out["segments"])


def test_clock_tone_transfer(sample):
    tone = dict(frequency_hz=12e6, voltage_mv_rms=300, current_ma_rms=2)
    cfg = dict(sources=["DRIVER"], source_tones={"DRIVER": tone}, refine=False)
    r = run_study(sample, PowerIntent(), "exposure", cfg)
    assert r["tone_coverage"]["DRIVER"] > 0
    row = r["segments"][0]
    assert row["tone"]["injected_ua_rms"] == pytest.approx(
        2 * 3.14159265 * 12e6 * row["mutual_pf"] * 1e-12 * 300 * 1e3
    )
    assert row["tone"]["open_circuit_mv_rms"] > 0


def test_clock_discovery_without_specific_names(sample):
    sample.components = [Component("Y7", "osc", "A", 0, 0, value="Crystal 24MHz")]
    sample.pads = [
        Pad("Y7", "1", "DRIVER", "A", 1, -0.34, 0.2, 0.2),
        Pad("Y7", "2", "OTHER", "A", 4, -2, 0.2, 0.2),
    ]
    r = run_study(sample, PowerIntent(), "exposure", dict(refine=False))
    assert r["devices"] and "DRIVER" in r["devices"][0]["nets"]
    assert any(t["aggressor"] == "DRIVER" and t["victim"] == "ETH_P" for t in r["segments"])


def test_no_whole_pair_width_prescription_and_batched_screen(sample):
    r = scan_board_impedance(
        sample, nets=["ETH_P", "ETH_N"], dp_target_ohm=35, dp_override_protocol=True
    ).to_compact_dict()
    pair = r["diff_pairs"][0]
    assert pair["section_stats"]["outside_mm"] > 0 and pair.get("suggested_width_mm") is None
    assert "把线宽" not in pair["fix_suggestion"]
    cfg = dict(
        pair=["ETH_P", "ETH_N"],
        candidates=[
            dict(width_mm=0.25, gap_mm=0.22),
            dict(width_mm=1, gap_mm=0.2),
            dict(width_mm=0.25, gap_mm=0.22),
            dict(width_mm=0.12, gap_mm=0.16),
        ],
        min_width_mm=0.13,
        etch_delta_mm=0.01,
        max_span_mm=0.9,
    )
    out = run_study(sample, PowerIntent(), "tradeoff", cfg)
    assert out["rejected"] == dict(duplicate=1, span=1, process=1)
    assert out["evaluated"] == 1 and "dominated" in out["baseline"]
    assert sample.traces[0].width_mm == 0.2


def test_field_preview_accounts_for_etch_range(sample):
    out = run_study(
        sample,
        PowerIntent(),
        "tradeoff",
        dict(
            pair=["ETH_P", "ETH_N"],
            candidates=[dict(width_mm=0.20, gap_mm=0.23), dict(width_mm=0.25, gap_mm=0.25)],
            solver="field_2d",
            etch_delta_mm=0.01,
        ),
    )
    assert out["evaluated"] == 2 and out["solver"] == "field_2d"
    for row in [out["baseline"], *out["candidates"]]:
        assert 0 < row["z_diff_ohm"] < float("inf")
        assert row["tolerance_error_ohm"] >= row["error_ohm"]
    assert out["candidates"][0]["z_diff_ohm"] != out["candidates"][1]["z_diff_ohm"]


def test_solid_copper_thin_tongue_and_evidenced_paths(sample):
    sample.components = [Component("D8", "esd", "A", 0, 0, value="ESD protection TVS")]
    sample.pads = [
        Pad("D8", "1", "DRIVER", "A", 1, -0.34, 0.2, 0.2),
        Pad("D8", "6", "DRIVER", "A", 9, -0.34, 0.2, 0.2),
        Pad("D8", "3", "ETH_P", "A", 0, 0, 0.2, 0.2),
        Pad("D8", "2", "GND", "A", 1, -3, 0.2, 0.2),
    ]
    sample.polygons = [
        CopperPolygon(
            "GND", "A", ((0, -5), (3, -5), (3, -4), (7, -4), (7, -3.9), (3, -3.9), (3, -2), (0, -2))
        ),
        CopperPolygon("GND", "A", ((12, -5), (14, -5), (14, -3), (12, -3))),
    ]

    def scan(**cfg):
        return run_study(sample, PowerIntent(), "hazards", cfg)

    r = scan()
    assert r["counts"]["thin_extensions"] >= 1 and r["counts"]["unanchored"] == 1
    assert r["unresolved"] == 1 and r["links"][0]["status"] == "same_net_path"
    evidence = [
        dict(ref="D8", pins=[1, 6], evidence="verified model"),
        dict(ref="D8", pins=[1, 3], evidence="synthetic conflict"),
    ]
    verified = scan(internal_links=evidence)
    assert verified["counts"]["parallel_paths"] == verified["counts"]["internal_conflicts"] == 1
    assert verified["links"][0]["status"] == "internal_net_conflict"


@pytest.mark.integration
def test_savepoint_with_real_board(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "home"))
    src = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    board = tmp_path / src.name
    shutil.copyfile(src, board)
    repo = HardwareRepo(tmp_path)
    repo.init()

    client = McpSyncTestClient()

    def commit(head, **kwargs):
        return client.call_dict(
            "eprjphys_workbench_transaction",
            dict(
                board_path=str(board),
                repo_root=str(tmp_path),
                message="revision",
                expected_head=head,
                **kwargs,
            ),
        )

    invalid = commit("unborn", review={"source_tones": {"DRIVER": {"frequency_hz": -1}}})
    assert invalid["error_code"] == "INVALID_ARGUMENT" and "frequency_hz" in invalid["message"]
    assert not repo.list_locks() and not repo.log()
    first = commit("unborn")
    assert first["ok"] and first["report_id"] and first["created"], first
    assert "metrics" in first["review"]
    assert not first["release_review"]["ready"]
    assert "not_release_target" in first["release_review"]["gaps"]
    assert commit("unborn")["error_code"] == "STALE_HEAD"
    same = commit(first["commit_id"])
    assert same["reused"] and same["report_id"] == first["report_id"]
    assert same["release_review"] == first["release_review"]
    next_rev = commit(first["commit_id"], review={"rise_ps": 333})
    assert next_rev["ok"] and not next_rev["comparison"]["comparable"]
    assert not next_rev["release_review"]["comparison_supported"]
    data = json.loads(repo.get_blob(repo.get_commit("HEAD")["settings_blob"]))
    assert data["review"]["rise_ps"] == 333
    assert not repo.list_locks() and len(repo.log()) == 2


def test_release_evidence_distinguishes_ci_success_from_incomplete_review():
    from eprjphys.vcs.ci_runner import _evaluate_impedance_gates, _release_review
    from eprjphys.vcs.manifest import GatesConfig

    report = dict(
        exit_code=0,
        target="tapeout-signoff",
        source_integrity_verified=True,
        signoff={"level": "full"},
        stages=[dict(name="native_drc", executed=True)],
        design_review={"incomplete": False},
        metrics=dict(impedance_violations=0, electrical_errors=0),
    )
    assert _release_review(report)["ready"]
    summary = dict(violations_count=4)
    findings, metrics = _evaluate_impedance_gates(summary, GatesConfig(), "physics")
    assert findings[0]["severity"] == "warning"
    report.update(metrics=metrics, findings=findings, design_review={"incomplete": True})
    status = _release_review(report)
    assert not status["ready"] and status["warning_count"] == 1
    assert set(status["gaps"]) == {
        "schematic_erc_or_netcheck_missing", "impedance_violations", "physical_review_incomplete"
    }
    for budget, severity in ((0, "error"), (4, None)):
        rows, _ = _evaluate_impedance_gates(
            summary, GatesConfig(max_impedance_violations=budget), "physics"
        )
        assert (rows[0]["severity"] if rows else None) == severity
