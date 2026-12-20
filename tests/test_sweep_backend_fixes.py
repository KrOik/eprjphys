"""Regression tests for the 4 backend defects from the full browser test sweep."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.capacitor_derating import resolve_capacitor_derating
from eprjphys.core.component_models import CapacitorModelSpec, normalize_capacitor_model_dict
from eprjphys.core.intent import (
    SeriesLinkIntent,
    draft_power_intent_from_board,
    power_intent_from_dict,
)
from eprjphys.solvers.board_studies import run_study
from eprjphys.solvers.gnd_return import _auto_detect_decaps
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.xs_field_2d import CrossSection2D, solve_cross_section
from eprjphys.vcs.store import HardwareRepo, LockConflictError, StaleBaseError

DEMO_BOARD = (
    Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
)


# ---------------------------------------------------------------------------
# 1. CapacitorModelSpec accepts/preserves `part` & normalizes UI/BOM aliases
# ---------------------------------------------------------------------------


def test_capacitor_model_spec_accepts_part_and_aliases() -> None:
    spec = CapacitorModelSpec.from_dict(
        {
            "part": "GRM155R61A104KA01D",
            "c_nf": 100,
            "esr_mohm": 15,
            "esl_nh": 0.4,
            "rated_v": 10.0,
            "dielectric": "X5R",
        }
    )
    assert spec.part == "GRM155R61A104KA01D"
    assert spec.nominal_f == pytest.approx(100e-9)
    assert spec.esr_ohm == pytest.approx(0.015)
    assert spec.esl_h == pytest.approx(0.4e-9)
    assert spec.rated_v == 10.0
    assert spec.dielectric == "X5R"

    # Nested dict inside `part` (from Joint Optimization BOM writeback)
    nested = CapacitorModelSpec.from_dict(
        {
            "part": {
                "mpn": "C0402C104K8PACTU",
                "nominal_f": 1e-7,
                "rated_v": 10.0,
                "dielectric": "X5R",
                "esr_ohm": 0.02,
                "esl_h": 0.35e-9,
                "kappa_rated": 0.7,
            },
            "c_nf": 100,
        }
    )
    assert nested.part == "C0402C104K8PACTU"
    assert nested.nominal_f == pytest.approx(1e-7)
    assert nested.esr_ohm == pytest.approx(0.02)
    assert nested.kappa_rated == pytest.approx(0.7)

    # Derating and power_intent_from_dict handle `part` without TypeError
    derated = resolve_capacitor_derating(
        None,
        1e-7,
        3.3,
        model_spec={
            "nominal_f": 1e-7,
            "rated_v": 10.0,
            "dielectric": "X7R",
            "part": "CL05B104KP5NNNC",
        },
    )
    assert derated["effective_f"] > 0

    intent = power_intent_from_dict(
        {
            "models": {
                "capacitors": {
                    "C2": {
                        "part": "CL05B104KP5NNNC",
                        "c_nf": 100,
                        "esr_mohm": 12,
                        "esl_nh": 0.45,
                        "rated_v": 16.0,
                        "dielectric": "X7R",
                    }
                }
            }
        }
    )
    c2 = intent.models["capacitors"]["C2"]
    assert c2["part"] == "CL05B104KP5NNNC"
    assert c2["nominal_f"] == pytest.approx(100e-9)
    assert c2["esr_ohm"] == pytest.approx(0.012)
    assert c2["esl_h"] == pytest.approx(0.45e-9)
    assert "c_nf" not in c2

    # gnd-return identify with `part` in models.capacitors must not crash
    board = load_jlc_board(DEMO_BOARD)
    board_intent = draft_power_intent_from_board(board)
    board_intent.models = {
        "capacitors": {
            "C1": normalize_capacitor_model_dict(
                {"part": "GRM155R61A104KA01D", "c_nf": 100, "esr_mohm": 15, "esl_nh": 0.4}
            )
        }
    }
    gnd_net = board_intent.ground_nets[0] if board_intent.ground_nets else "GND"
    layers = [layer.name for layer in board.copper_layers()]
    caps = _auto_detect_decaps(board, gnd_net, layers, intent=board_intent)
    assert isinstance(caps, list)


# ---------------------------------------------------------------------------
# 2. SeriesLinkIntent accepts canonical fields and net_a / net_b / dcr / r_mohm
# ---------------------------------------------------------------------------


def test_series_link_intent_accepts_net_a_net_b_and_canonical() -> None:
    canonical = SeriesLinkIntent.from_dict(
        {
            "refdes": "FB1",
            "input_net": "+3V3",
            "output_net": "AVDD",
            "resistance_ohm": 0.05,
            "esl_h": 1e-9,
        }
    )
    assert canonical.input_net == "+3V3"
    assert canonical.output_net == "AVDD"
    assert canonical.resistance_ohm == pytest.approx(0.05)

    aliased = SeriesLinkIntent.from_dict(
        {
            "refdes": "FB2",
            "net_a": "+5V",
            "net_b": "+5V_FILT",
            "dcr_ohm": 0.08,
            "esl_nh": 2.5,
        }
    )
    assert aliased.input_net == "+5V"
    assert aliased.output_net == "+5V_FILT"
    assert aliased.resistance_ohm == pytest.approx(0.08)
    assert aliased.esl_h == pytest.approx(2.5e-9)

    intent = power_intent_from_dict(
        {
            "series_links": [
                {
                    "refdes": "R10",
                    "net_a": "+3V3",
                    "net_b": "VDD_ANA",
                    "r_mohm": 25,
                    "i_max_a": 1.5,
                }
            ]
        }
    )
    assert len(intent.series_links) == 1
    sl = intent.series_links[0]
    assert sl.refdes == "R10"
    assert sl.input_net == "+3V3"
    assert sl.output_net == "VDD_ANA"
    assert sl.resistance_ohm == pytest.approx(0.025)

    with pytest.raises(ValueError, match="distinct nets"):
        SeriesLinkIntent.from_dict({"refdes": "FB3", "net_a": "VCC", "net_b": "VCC"})


# ---------------------------------------------------------------------------
# 3. SI fabband/section accepts ±12% + solder mask disabled + bem/fdm/closed_form
# ---------------------------------------------------------------------------


def test_si_fabband_bem_soldermask_disabled_12pct_succeeds() -> None:
    board = load_jlc_board(DEMO_BOARD)
    intent = draft_power_intent_from_board(board)
    cfg = {
        "fields": True,
        "tolerance_pct": 12,
        "process": {"h_pct": 12, "er_pct": 12, "t_pct": 12, "width_pct": 12},
        "include_soldermask": False,
        "solver": "bem",
        "backend": "bem",
        "field_backend": "bem",
        "resolution": 6,
        "compare": False,
    }
    result = run_study(board, intent, "fabband", cfg)
    assert "fab_band_violations_count" in result
    assert "section" in result
    assert result["section"]["z0_ohm"] > 0

    # Also verify closed_form and fdm aliases
    report_cf = scan_board_impedance(
        board,
        tolerance_pct=12.0,
        include_soldermask=False,
        solver="closed_form",
    )
    assert report_cf.include_soldermask is False

    xs = CrossSection2D(width_mm=0.2, h_mm=0.2, t_mm=0.035, er=4.2)
    res_bem = solve_cross_section(xs, backend="bem", resolution=6)
    res_fdm = solve_cross_section(xs, backend="fdm", resolution=6)
    assert res_bem["z0_ohm"] > 0
    assert res_fdm["z0_ohm"] > 0

    with pytest.raises(ValueError, match="Unknown impedance solver"):
        scan_board_impedance(board, solver="bogus_solver")
    with pytest.raises(ValueError, match="Invalid mesh resolution or field backend"):
        solve_cross_section(xs, backend="bogus_backend", resolution=6)


# ---------------------------------------------------------------------------
# 4. VCS lock + branch switch re-bases active lock cleanly (no 409 conflict)
# ---------------------------------------------------------------------------


def test_vcs_lock_follows_branch_switch_without_stale_base(tmp_path: Path) -> None:
    repo_root = tmp_path / "vcs_branch_lock"
    repo_root.mkdir()
    board_file = repo_root / "PCB.epro2"
    v1_bytes = DEMO_BOARD.read_bytes()
    board_file.write_bytes(v1_bytes)

    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board_file, "main v1", author="alice")

    # Acquire binary lock on main pinned to c1
    lock = repo.acquire_lock(
        board_file,
        "alice",
        base_sha256=c1["source_sha256"],
        reason="Editing PCB",
    )

    # Create and switch to feature branch, commit v2 on feature
    repo.create_branch("feat/pdn")
    repo.switch_branch("feat/pdn")
    v2_bytes = v1_bytes + b"\x00"
    board_file.write_bytes(v2_bytes)
    c2 = repo.commit(
        board_file,
        "feature v2",
        author="alice",
        owner="alice",
        lock_token=lock["lock_id"],
        require_lock=True,
    )
    assert c2["source_sha256"] != c1["source_sha256"]

    # Switch back to main (HEAD is c1, different from feature's c2) and commit cleanly
    repo.switch_branch("main")
    active_locks = repo.list_locks(include_expired=False)
    assert len(active_locks) == 1
    assert active_locks[0]["base_sha256"] == c1["source_sha256"]

    v3_bytes = v1_bytes + b"\x01"
    board_file.write_bytes(v3_bytes)
    c3 = repo.commit(
        board_file,
        "main v3 after switch",
        author="alice",
        owner="alice",
        lock_token=lock["lock_id"],
        require_lock=True,
    )
    assert c3["parent_ids"] == [c1["commit_id"]]

    # Another owner is still blocked by the lock on both branches
    with pytest.raises(LockConflictError):
        repo.commit(board_file, "bob sneak", author="bob")

    # Explicitly supplying an outdated base_sha256 still raises StaleBaseError
    with pytest.raises(StaleBaseError):
        repo.verify_lock_for_write(
            "PCB.epro2",
            "alice",
            base_sha256="0" * 64,
            lock_token=lock["lock_id"],
        )
