"""Tests for eprjphys.yaml waiver application in standalone gates and scope normalization."""

from __future__ import annotations

import textwrap
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.gate_service import run_pcb_gate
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
