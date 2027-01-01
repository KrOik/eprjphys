"""Tests for eprjphys.yaml waiver application in standalone gates and scope normalization."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.routers.gate import handle_gate_collision
from eprjphys.mcp.schemas.gate import GateCollisionRequest
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.gate_service import run_gate_collision, run_pcb_gate
from eprjphys.solvers.collision_3d import (
    BoardSurface3D,
    Collision3DFinding,
    Collision3DResult,
)
from eprjphys.vcs.ci.signoff import (
    _waiver_matches_finding,
    apply_gate_waivers,
    load_gate_manifest_waivers,
)
from eprjphys.vcs.manifest import WaiverEntry
from helpers.board_builders import make_board
from helpers.bridge_http import post_json as _post_json
from helpers.bridge_http import serve_bridge


def _write_manifest(root: Path, waivers_yaml: str, *, fail_on_expired: bool = True) -> Path:
    manifest_p = root / "eprjphys.yaml"
    header = textwrap.dedent(
        f"""\
        schema_version: eprjphys/manifest/v1
        project:
          name: waiver-test
          board: board.kicad_pcb
          backend: auto
          default_branch: main
        targets:
          pr-fast:
            stages: [integrity, constraints]
            dx_mm: 0.5
        gates:
          fail_on_expired_waivers: {"true" if fail_on_expired else "false"}
        waivers:
        """
    )
    body = textwrap.indent(textwrap.dedent(waivers_yaml).strip(), "  ")
    manifest_p.write_text(f"{header}{body}\n", encoding="utf-8")
    return manifest_p


def _sample_board_with_dfm_and_padcheck_issues() -> BoardGeometry:
    return make_board(name="waiver-board")


def test_waiver_matches_finding_normalizes_comma_whitespace() -> None:
    waiver = WaiverEntry(
        rule_id="COLLISION3D_INTERSECTION",
        scope="U1, C4",
        reason="Mechanical clearance approved",
        approved_by="human:engineer",
        expires_on="2099-01-01",
    )
    # CI S5 format (no space)
    assert _waiver_matches_finding(
        waiver, {"rule_id": "COLLISION3D_INTERSECTION", "refdes": "U1,C4"}
    )
    # Standalone 3D list format
    assert _waiver_matches_finding(
        waiver, {"rule_id": "COLLISION3D_INTERSECTION", "refs": ["U1", "C4"]}
    )
    # Explicit prefix with spaces
    prefixed = WaiverEntry(
        rule_id="COLLISION3D_INTERSECTION",
        scope="refdes:U1, C4",
        reason="Approved",
    )
    assert _waiver_matches_finding(
        prefixed, {"rule_id": "COLLISION3D_INTERSECTION", "refdes": "U1,C4"}
    )
    assert _waiver_matches_finding(
        prefixed, {"rule_id": "COLLISION3D_INTERSECTION", "refs": ["U1", "C4"]}
    )
    # Non-matching pair stays False
    assert not _waiver_matches_finding(
        waiver, {"rule_id": "COLLISION3D_INTERSECTION", "refdes": "J2,C12"}
    )


def test_load_gate_manifest_waivers_handles_missing_manifest(tmp_path: Path) -> None:
    waivers, fail_on_expired = load_gate_manifest_waivers(
        repo_root=tmp_path,
        board_path=tmp_path / "board.kicad_pcb",
    )
    assert waivers == []
    assert fail_on_expired is True


def test_apply_gate_waivers_collision_and_expired_policy() -> None:
    raw = {
        "passed": False,
        "verdict_status": "fail",
        "strict": False,
        "error_count": 1,
        "warning_count": 1,
        "coverage_ratio": 1.0,
        "category_counts": {
            "overlap": 1,
            "contact": 1,
            "touch": 1,
            "height": 0,
            "out_of_board": 0,
            "missing_model": 0,
            "unmapped": 0,
            "coverage_pct": 100,
        },
        "findings": [
            {
                "code": "INTERSECTION",
                "severity": "error",
                "message": "Overlap U1 and C4",
                "fix": "Move C4",
                "refs": ["U1", "C4"],
            },
            {
                "code": "TOUCH",
                "severity": "warning",
                "message": "Touch J2 and C12",
                "fix": "Check",
                "refs": ["J2", "C12"],
            },
        ],
    }
    waivers = [
        WaiverEntry(
            rule_id="COLLISION3D_INTERSECTION",
            scope="U1, C4",
            reason="Mechanical housing clearance verified",
            approved_by="human:engineer",
            expires_on="2099-01-30",
        )
    ]
    out = apply_gate_waivers("collision", raw, waivers, today=date(2026, 12, 29))
    assert out["passed"] is True
    assert out["verdict_status"] == "waived"
    assert out["error_count"] == 0
    assert out["warning_count"] == 1
    assert out["waived_count"] == 1
    assert out["category_counts"]["overlap"] == 0
    assert out["category_counts"]["contact"] == 1
    assert out["category_counts"]["waived"] == 1
    assert len(out["findings"]) == 1
    assert out["findings"][0]["code"] == "TOUCH"
    assert len(out["waived_findings"]) == 1
    assert out["waived_findings"][0]["code"] == "INTERSECTION"
    assert out["waived_findings"][0]["waived_by"]["approved_by"] == "human:engineer"

    # Expired waiver with fail_on_expired_waivers=True emits WAIVER_EXPIRED error
    expired_waivers = [
        WaiverEntry(
            rule_id="COLLISION3D_INTERSECTION",
            scope="U1, C4",
            reason="Old approval",
            approved_by="human:engineer",
            expires_on="2025-01-01",
        )
    ]
    out_exp = apply_gate_waivers(
        "collision",
        raw,
        expired_waivers,
        fail_on_expired_waivers=True,
        today=date(2026, 12, 29),
    )
    assert out_exp["passed"] is False
    assert out_exp["verdict_status"] == "fail"
    assert out_exp["waived_findings"] == []
    assert any(f.get("rule_id") == "WAIVER_EXPIRED" for f in out_exp["findings"])


@pytest.mark.integration
def test_bridge_gate_endpoints_apply_manifest_waivers_and_pagination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_manifest(
        tmp_path,
        """
        - rule_id: PADCHECK_MASK_MERGE
          scope: "U1, C4"
          reason: "Shared mask opening approved"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        - rule_id: D011
          scope: "U1"
          reason: "Silkscreen clipped at fab"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        - rule_id: COLLISION3D_INTERSECTION
          scope: "U1, C4"
          reason: "Mechanical clearance approved"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        """,
    )
    board = _sample_board_with_dfm_and_padcheck_issues()

    # Mock solvers so the HTTP endpoint test is fast, deterministic, and tests pagination + waivers
    def fake_padcheck(_board: Any, **_kwargs: Any) -> dict[str, Any]:
        active_105 = [
            {
                "code": "SHORT",
                "severity": "warning",
                "message": f"Warn #{i}",
                "refdes": [f"R{i}"],
                "nets": ["SIG"],
            }
            for i in range(105)
        ]
        return {
            "schema": "eprjphys-gate-padcheck/1",
            "gate": "padcheck",
            "ok": False,
            "runnable": True,
            "verdict": "fail",
            "strict": False,
            "findings": [
                {
                    "code": "MASK_MERGE",
                    "severity": "error",
                    "message": "Mask merge between U1 and C4",
                    "refdes": ["U1", "C4"],
                    "nets": ["VCC", "GND"],
                },
                *active_105,
            ],
            "skipped": [],
            "summary": {"errors": 1, "warnings": 105, "infos": 0},
        }

    def fake_dfm(_board: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "schema": "eprjphys-gate-dfm/1",
            "gate": "dfm",
            "ok": True,
            "runnable": True,
            "verdict": "conditional",
            "strict": False,
            "findings": [
                {
                    "code": "D011",
                    "severity": "warning",
                    "message": "Silkscreen overlaps U1 pad",
                    "refdes": ["U1"],
                }
            ],
            "skipped": [],
            "summary": {"errors": 0, "warnings": 1, "infos": 0, "score": 98, "penalty": 2},
        }

    def fake_collision(_mesh: Any, **_kwargs: Any) -> Collision3DResult:
        return Collision3DResult(
            findings=[
                Collision3DFinding(
                    code="INTERSECTION",
                    severity="error",
                    message="U1 and C4 overlap",
                    fix="Separate U1 and C4",
                    refs=("U1", "C4"),
                    location_mm=(42.5, 18.2, 1.6),
                ),
                Collision3DFinding(
                    code="TOUCH",
                    severity="warning",
                    message="J2 and C12 touch",
                    fix="Verify clearance",
                    refs=("J2", "C12"),
                    location_mm=(18.4, 24.0, 1.6),
                ),
            ],
            board=BoardSurface3D(
                solid_id=0,
                aabb_min=(0.0, 0.0, 0.0),
                aabb_max=(40.0, 30.0, 1.6),
                top_z_mm=1.6,
                bottom_z_mm=0.0,
                xy_area_mm2=1200.0,
            ),
            solids_count=3,
            mapped_components={"U1": [1], "C4": [2]},
            unmapped_solid_ids=[],
            missing_model_refs=[],
            not_exported_refs=[],
            total_components=2,
            covered_components=2,
            coverage_ratio=1.0,
            strict=False,
            error_count=1,
            warning_count=1,
            verdict_status="fail",
            passed=False,
        )

    import eprjphys.server.bridge.handlers_gates as hg

    monkeypatch.setattr(hg, "run_padcheck", fake_padcheck)
    monkeypatch.setattr(hg, "run_copper_dfm", fake_dfm)
    monkeypatch.setattr(hg, "audit_collision_3d", fake_collision)

    server = create_bridge_server(host="127.0.0.1", port=0)
    with serve_bridge(server) as (_, base_url):
        cached = CachedBoardEntry("tok-waiver", "board.kicad_pcb", board, PowerIntent())
        server.board_cache.put(cached)

        # 1. Padcheck: waived error clears blocking status and pagination slices only 105 active
        status, pc = _post_json(
            f"{base_url}/api/v1/gate/padcheck",
            {
                "board_token": cached.board_token,
                "repo_root": str(tmp_path),
                "paged": True,
            },
        )
        assert status == 200, f"{pc}"
        assert pc["passed"] is True
        assert pc["verdict"] == "waived"
        assert pc["summary"]["errors"] == 0
        assert pc["summary"]["warnings"] == 105
        assert pc["summary"]["waived"] == 1
        assert len(pc["waived_findings"]) == 1
        assert pc["waived_findings"][0]["code"] == "MASK_MERGE"
        assert pc["findings_slice"]["total"] == 105
        assert len(pc["findings"]) == 100

        # 2. DFM: waived D011 restores score to 100 and moves finding to waived_findings
        status, dfm = _post_json(
            f"{base_url}/api/v1/gate/dfm",
            {
                "board_token": cached.board_token,
                "repo_root": str(tmp_path),
            },
        )
        assert status == 200
        assert dfm["passed"] is True
        assert dfm["verdict"] == "waived"
        assert dfm["summary"]["warnings"] == 0
        assert dfm["summary"]["waived"] == 1
        assert dfm["summary"]["score"] == 100
        assert dfm["findings"] == []
        assert len(dfm["waived_findings"]) == 1
        assert dfm["waived_findings"][0]["code"] == "D011"

        # 3. 3D Collision: waived U1,C4 INTERSECTION updates verdict_status="waived" & passed=True
        obj_text = "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        status, c3d = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {
                "board_token": cached.board_token,
                "repo_root": str(tmp_path),
                "obj_text": obj_text,
            },
        )
        assert status == 200
        assert c3d["passed"] is True
        assert c3d["verdict_status"] == "waived"
        assert c3d["error_count"] == 0
        assert c3d["warning_count"] == 1
        assert c3d["waived_count"] == 1
        assert len(c3d["findings"]) == 1
        assert c3d["findings"][0]["code"] == "TOUCH"
        assert len(c3d["waived_findings"]) == 1
        assert c3d["waived_findings"][0]["code"] == "INTERSECTION"


def test_run_pcb_gate_applies_manifest_waivers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_manifest(
        tmp_path,
        """
        - rule_id: D011
          scope: "U1"
          reason: "Approved silkscreen overlap"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        """,
    )
    board_file = tmp_path / "board.kicad_pcb"
    board_file.write_text("(kicad_pcb)", encoding="utf-8")

    board = _sample_board_with_dfm_and_padcheck_issues()

    class _FakeSelected:
        def __init__(self) -> None:
            self.board = board
            self.scope = {"scope": "board"}

        def require_single(self) -> None:
            return None

    class _FakeProject:
        def select(self, _idx: int | None) -> _FakeSelected:
            return _FakeSelected()

    import eprjphys.solvers.copper_dfm as copper_dfm_mod

    monkeypatch.setattr(
        copper_dfm_mod,
        "run_copper_dfm",
        lambda _b, **_kw: {
            "schema": "eprjphys-gate-dfm/1",
            "gate": "dfm",
            "ok": False,
            "runnable": True,
            "verdict": "fail",
            "strict": True,
            "findings": [
                {
                    "code": "D011",
                    "severity": "error",
                    "message": "Silkscreen overlaps U1",
                    "refdes": ["U1"],
                }
            ],
            "skipped": [],
            "summary": {"errors": 1, "warnings": 0, "infos": 0, "score": 98, "penalty": 2},
        },
    )

    out = run_pcb_gate("dfm", board_file, project=_FakeProject(), strict=True)  # type: ignore[arg-type]
    assert out["ok"] is True
    assert out["passed"] is True
    assert out["verdict"] == "waived"
    assert out["findings"] == []
    assert len(out["waived_findings"]) == 1
    assert out["waived_findings"][0]["code"] == "D011"
    assert out["summary"]["errors"] == 0
    assert out["summary"]["waived"] == 1
    assert out["summary"]["score"] == 100


@pytest.mark.parametrize("code", ["UNMAPPED", "TOUCH", "HEIGHT", "OUT_OF_BOARD", "NO_3D_MODEL"])
def test_apply_gate_waivers_collision_preserves_conditional_with_unrelated_waivers(
    code: str,
) -> None:
    """Case 1A: unrelated waiver must never upgrade conditional collision verdict to pass."""
    raw = {
        "passed": True,
        "verdict_status": "conditional",
        "strict": False,
        "error_count": 0,
        "warning_count": 1,
        "coverage_ratio": 1.0,
        "category_counts": {
            "overlap": 0,
            "contact": 0,
            "touch": 0,
            "height": 0,
            "out_of_board": 0,
            "missing_model": 0,
            "unmapped": 1 if code == "UNMAPPED" else 0,
            "coverage_pct": 100,
        },
        "findings": [
            {
                "code": code,
                "severity": "warning",
                "message": f"Active {code} warning",
                "fix": "Inspect 3D geometry",
                "refs": ["U1"],
            }
        ],
    }
    unrelated = [
        WaiverEntry(
            rule_id="D002",
            scope="U9",
            reason="Unrelated DFM waiver",
            approved_by="human:engineer",
            expires_on="2099-01-30",
        )
    ]
    out = apply_gate_waivers("collision", raw, unrelated, today=date(2026, 12, 29))
    assert out["passed"] is True
    assert out["verdict_status"] == "conditional"
    assert out["error_count"] == 0
    assert out["warning_count"] == 1
    assert out["waived_count"] == 0
    assert out["waived_findings"] == []
    assert len(out["findings"]) == 1
    assert out["findings"][0]["code"] == code

    # Incomplete model coverage (< 1.0) with 0 warnings also stays conditional (even if strict=True)
    for strict_flag in (False, True):
        low_cov = {
            "passed": True,
            "verdict_status": "conditional",
            "strict": strict_flag,
            "error_count": 0,
            "warning_count": 0,
            "coverage_ratio": 0.5,
            "findings": [],
        }
        out_cov = apply_gate_waivers("collision", low_cov, unrelated, today=date(2026, 12, 29))
        assert out_cov["passed"] is True
        assert out_cov["verdict_status"] == "conditional"
        assert out_cov["waived_count"] == 0

    # Clean report (0 errors, 0 warnings, coverage 1.0) with unrelated waiver stays pass
    clean = {
        "passed": True,
        "verdict_status": "pass",
        "strict": False,
        "error_count": 0,
        "warning_count": 0,
        "coverage_ratio": 1.0,
        "findings": [],
    }
    out_clean = apply_gate_waivers("collision", clean, unrelated, today=date(2026, 12, 29))
    assert out_clean["passed"] is True
    assert out_clean["verdict_status"] == "pass"
    assert out_clean["waived_count"] == 0


def _make_collision_result(
    *,
    strict: bool,
    findings: list[Collision3DFinding],
    coverage_ratio: float = 1.0,
) -> Collision3DResult:
    err_cnt = sum(1 for f in findings if f.severity == "error")
    warn_cnt = sum(1 for f in findings if f.severity == "warning")
    if err_cnt > 0:
        verdict_status = "fail"
    elif warn_cnt > 0 or coverage_ratio < 1.0:
        verdict_status = "conditional"
    else:
        verdict_status = "pass"
    return Collision3DResult(
        findings=findings,
        board=BoardSurface3D(
            solid_id=0,
            aabb_min=(0.0, 0.0, 0.0),
            aabb_max=(40.0, 30.0, 1.6),
            top_z_mm=1.6,
            bottom_z_mm=0.0,
            xy_area_mm2=1200.0,
        ),
        solids_count=4,
        mapped_components={"U1": [1], "C4": [2], "J2": [3]},
        unmapped_solid_ids=[],
        missing_model_refs=[],
        not_exported_refs=[],
        total_components=3,
        covered_components=3,
        coverage_ratio=coverage_ratio,
        strict=strict,
        error_count=err_cnt,
        warning_count=warn_cnt,
        verdict_status=verdict_status,
        passed=(err_cnt == 0),
    )


def _patch_collision_runtime(
    monkeypatch: pytest.MonkeyPatch,
    board: BoardGeometry,
    solver_fn: Any,
) -> None:
    import eprjphys.orchestration.board_cache as board_cache_mod
    import eprjphys.server.bridge.handlers_gates as hg
    import eprjphys.services.gate_service as gs
    import eprjphys.solvers.collision_3d as c3d_mod

    monkeypatch.setattr(c3d_mod, "audit_collision_3d", solver_fn)
    monkeypatch.setattr(hg, "audit_collision_3d", solver_fn)
    monkeypatch.setattr(
        hg.project_cache,
        "read_project",
        lambda *_a, **_kw: type(
            "_Selected",
            (),
            {"board": board, "scope": {}, "require_single": lambda self: None},
        )(),
    )
    monkeypatch.setattr(board_cache_mod, "load_board_cached", lambda *_a, **_kw: board)
    monkeypatch.setattr(gs, "load_board", lambda *_a, **_kw: board)


@pytest.mark.integration
def test_collision_gate_cross_entrypoint_parity_strict_waivers_conditional_and_expired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Case 1B + non-strict warnings + expired waivers: Bridge, MCP, and CLI stay identical."""
    board_file = tmp_path / "board.kicad_pcb"
    board_file.write_text("(kicad_pcb)", encoding="utf-8")
    obj_file = tmp_path / "board.obj"
    obj_file.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
    board = _sample_board_with_dfm_and_padcheck_issues()

    def _fake_solver(_mesh: Any, *, strict: bool = False, **_kwargs: Any) -> Collision3DResult:
        sev = "error" if strict else "warning"
        findings = [
            Collision3DFinding(
                code="TOUCH",
                severity=sev,
                message="J2 and C4 touch",
                fix="Verify clearance",
                refs=("J2", "C4"),
                location_mm=(10.0, 10.0, 1.6),
            ),
            Collision3DFinding(
                code="HEIGHT",
                severity=sev,
                message="U1 slight Z offset",
                fix="Verify Z height",
                refs=("U1",),
                location_mm=(12.0, 12.0, 1.6),
            ),
            Collision3DFinding(
                code="UNMAPPED",
                severity=sev,
                message="Unmapped solid near U2",
                fix="Check solid mapping",
                refs=("U2",),
                location_mm=(14.0, 14.0, 1.6),
            ),
        ]
        return _make_collision_result(strict=strict, findings=findings)

    _patch_collision_runtime(monkeypatch, board, _fake_solver)

    # 1) Case 1B: strict=True with 3 valid waivers -> all 3 entrypoints pass with verdict="waived"
    _write_manifest(
        tmp_path,
        """
        - rule_id: COLLISION3D_TOUCH
          scope: "J2, C4"
          reason: "Connector contact approved"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        - rule_id: COLLISION3D_HEIGHT
          scope: "U1"
          reason: "Standoff height approved"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        - rule_id: COLLISION3D_UNMAPPED
          scope: "U2"
          reason: "Mechanical shield approved"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        """,
    )

    server = create_bridge_server(host="127.0.0.1", port=0)
    with serve_bridge(server) as (_, base_url):
        status, bridge_res = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {"board_path": str(board_file), "obj_path": str(obj_file), "strict": True},
        )
        assert status == 200

        mcp_res = run_gate_collision(
            board_path=board_file,
            obj_path=str(obj_file),
            strict=True,
        )
        mcp_router_res = handle_gate_collision(
            GateCollisionRequest(
                board_path=str(board_file),
                obj_path=str(obj_file),
                strict=True,
            ),
            McpRuntimeContext(),
        )
        cli_code = cli_main(["ci", "collision", str(board_file), "--obj", str(obj_file), "--strict"])
        cli_res = json.loads(capsys.readouterr().out)

        assert cli_code == 0
        assert cli_res["ok"] is True
        for res in (bridge_res, mcp_res, mcp_router_res, cli_res):
            assert res["passed"] is True
            assert res["verdict_status"] == "waived"
            assert res["error_count"] == 0
            assert res["warning_count"] == 0
            assert res["waived_count"] == 3
            assert res["findings"] == []
            assert len(res["waived_findings"]) == 3

        # 2) Non-strict with unwaived warnings + unrelated D002 waiver -> all 3 return conditional
        _write_manifest(
            tmp_path,
            """
            - rule_id: D002
              scope: "R99"
              reason: "Unrelated DFM waiver"
              approved_by: "human:engineer"
              expires_on: "2099-01-30"
            """,
        )
        status, bridge_cond = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {"board_path": str(board_file), "obj_path": str(obj_file), "strict": False},
        )
        assert status == 200
        mcp_cond = run_gate_collision(
            board_path=board_file,
            obj_path=str(obj_file),
            strict=False,
        )
        cli_cond_code = cli_main(["ci", "collision", str(board_file), "--obj", str(obj_file)])
        cli_cond = json.loads(capsys.readouterr().out)

        assert cli_cond_code == 0
        assert cli_cond["ok"] is True
        for res in (bridge_cond, mcp_cond, cli_cond):
            assert res["passed"] is True
            assert res["verdict_status"] == "conditional"
            assert res["error_count"] == 0
            assert res["warning_count"] == 3
            assert res["waived_count"] == 0

        # 3) Expired collision waiver with fail_on_expired_waivers=True -> all 3 fail
        _write_manifest(
            tmp_path,
            """
            - rule_id: COLLISION3D_TOUCH
              scope: "J2, C4"
              reason: "Expired approval"
              approved_by: "human:engineer"
              expires_on: "2020-01-01"
            """,
            fail_on_expired=True,
        )
        status, bridge_exp = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {"board_path": str(board_file), "obj_path": str(obj_file), "strict": True},
        )
        assert status == 200
        mcp_exp = run_gate_collision(
            board_path=board_file,
            obj_path=str(obj_file),
            strict=True,
        )
        cli_exp_code = cli_main(
            ["ci", "collision", str(board_file), "--obj", str(obj_file), "--strict"]
        )
        cli_exp = json.loads(capsys.readouterr().out)

        assert cli_exp_code == 1
        assert cli_exp["ok"] is False
        for res in (bridge_exp, mcp_exp, cli_exp):
            assert res["passed"] is False
            assert res["verdict_status"] == "fail"
            assert res["waived_count"] == 0
            assert any(f.get("code") == "WAIVER_EXPIRED" for f in res["findings"])


def test_collision_gate_explicit_manifest_and_repo_root_non_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Explicit --manifest / --repo-root (CLI) and manifest_path / repo_root (MCP) work."""
    repo_dir = tmp_path / "repo"
    board_dir = repo_dir / "hardware" / "rev1"
    board_dir.mkdir(parents=True)
    board_file = board_dir / "board.kicad_pcb"
    board_file.write_text("(kicad_pcb)", encoding="utf-8")
    obj_file = board_dir / "board.obj"
    obj_file.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

    manifest_file = _write_manifest(
        repo_dir,
        """
        - rule_id: COLLISION3D_UNMAPPED
          scope: "U2"
          reason: "Mechanical shield approved in repo manifest"
          approved_by: "human:engineer"
          expires_on: "2099-01-30"
        """,
    )
    board = _sample_board_with_dfm_and_padcheck_issues()

    def _fake_solver(_mesh: Any, *, strict: bool = False, **_kwargs: Any) -> Collision3DResult:
        return _make_collision_result(
            strict=strict,
            findings=[
                Collision3DFinding(
                    code="UNMAPPED",
                    severity="error" if strict else "warning",
                    message="Unmapped solid U2",
                    fix="Check solid mapping",
                    refs=("U2",),
                    location_mm=(5.0, 5.0, 1.6),
                )
            ],
        )

    _patch_collision_runtime(monkeypatch, board, _fake_solver)

    # Without manifest_path/repo_root, strict mode does not see repo_dir/eprjphys.yaml -> fails
    assert cli_main(["ci", "collision", str(board_file), "--obj", str(obj_file), "--strict"]) == 1
    unwaived_cli = json.loads(capsys.readouterr().out)
    assert unwaived_cli["passed"] is False
    assert unwaived_cli["verdict_status"] == "fail"

    # CLI --manifest and --repo-root both discover and apply the waiver
    for extra_args in (
        ["--manifest", str(manifest_file)],
        ["--repo-root", str(repo_dir)],
    ):
        rc = cli_main(
            ["ci", "collision", str(board_file), "--obj", str(obj_file), "--strict", *extra_args]
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert out["ok"] is True
        assert out["passed"] is True
        assert out["verdict_status"] == "waived"
        assert out["waived_count"] == 1

    # MCP run_gate_collision and router handle_gate_collision with manifest_path / repo_root
    runtime = McpRuntimeContext()
    for kwargs in (
        {"manifest_path": str(manifest_file)},
        {"repo_root": str(repo_dir)},
    ):
        res_direct = run_gate_collision(
            board_path=board_file,
            obj_path=str(obj_file),
            strict=True,
            **kwargs,
        )
        res_router = handle_gate_collision(
            GateCollisionRequest(
                board_path=str(board_file),
                obj_path=str(obj_file),
                strict=True,
                **kwargs,
            ),
            runtime,
        )
        for res in (res_direct, res_router):
            assert res["passed"] is True
            assert res["verdict_status"] == "waived"
            assert res["error_count"] == 0
            assert res["waived_count"] == 1

