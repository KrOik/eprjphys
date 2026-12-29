"""End-to-end tests for Hardware VCS & CI/CD integration across package, MCP, CLI, and templates."""

from __future__ import annotations

import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import anyio
import pytest
import yaml

import eprjphys.vcs as vcs_pkg
from conftest import (
    STANDARD_TOOL_NAMES,
    McpSyncTestClient,
    open_mcp_session,
    parse_call_tool_dict,
)
from eprjphys.cli.main import main as cli_main

REPO_ROOT = Path(__file__).resolve().parent.parent
MINI_2LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
CI_TEMPLATES_DIR = REPO_ROOT / "docs" / "ci-templates"

_KICAD_BASE = """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 10 15)
    (property "Reference" "U1")
    (property "Value" "BUCK_REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 30 15)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 10 15) (end 30 15) (width 1.0) (layer "F.Cu") (net 1))
  (segment (start 12 15) (end 32 15) (width 1.0) (layer "B.Cu") (net 2))
  (via (at 12 15) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 2))
  (via (at 32 15) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 2))
)
"""

_KICAD_HEAD = """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 10 15)
    (property "Reference" "U1")
    (property "Value" "BUCK_REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 30 16)
    (property "Reference" "R1")
    (property "Value" "4.7k")
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 2 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 10 15) (end 30 16) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 12 15) (end 32 16) (width 1.0) (layer "B.Cu") (net 2))
  (via (at 12 15) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 2))
  (via (at 32 16) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 2))
)
"""


def _write_board(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.unit
def test_vcs_package_root_exports() -> None:
    expected = {
        "HardwareRepo",
        "VcsError",
        "LockConflictError",
        "TagGateError",
        "extract_board_snapshot",
        "compute_semantic_diff",
        "compute_semantic_diff_from_files",
        "attach_physics_diff",
        "to_ai_summary",
        "render_visual_diff_html",
        "ProjectManifest",
        "load_manifest",
        "generate_starter_manifest",
        "generate_ci_workflow_templates",
        "evaluate_constraints",
        "run_ci_pipeline",
        "emit_ci_json",
        "emit_sarif_210",
        "emit_junit_xml",
        "emit_pr_comment_markdown",
    }
    missing = expected - set(vcs_pkg.__all__)
    assert not missing
    for name in expected:
        assert hasattr(vcs_pkg, name)


@pytest.mark.unit
def test_docs_ci_templates_match_generators() -> None:
    expected_manifest = vcs_pkg.generate_starter_manifest()
    expected_workflows = vcs_pkg.generate_ci_workflow_templates("all")

    manifest_file = CI_TEMPLATES_DIR / "eprjphys.yaml"
    github_file = CI_TEMPLATES_DIR / "github-eprjphys-ci.yml"
    woodpecker_file = CI_TEMPLATES_DIR / "woodpecker.yml"
    gitea_file = CI_TEMPLATES_DIR / "gitea-eprjphys-ci.yml"

    assert manifest_file.read_text(encoding="utf-8") == expected_manifest
    assert (
        github_file.read_text(encoding="utf-8")
        == expected_workflows[".github/workflows/eprjphys-ci.yml"]
    )
    assert woodpecker_file.read_text(encoding="utf-8") == expected_workflows[".woodpecker.yml"]
    assert (
        gitea_file.read_text(encoding="utf-8")
        == expected_workflows[".gitea/workflows/eprjphys-ci.yml"]
    )

    parsed_manifest = vcs_pkg.load_manifest(manifest_file)
    assert vcs_pkg.validate_manifest(parsed_manifest) == []
    parsed_workflows: dict[Path, dict] = {}
    for wf in (github_file, woodpecker_file, gitea_file):
        loaded = yaml.safe_load(wf.read_text(encoding="utf-8"))
        assert isinstance(loaded, dict)
        parsed_workflows[wf] = loaded

    gh_doc = parsed_workflows[github_file]
    assert gh_doc["permissions"] == {"contents": "read"}
    assert gh_doc["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    gh_job = gh_doc["jobs"]["hardware-signoff"]
    assert gh_job["permissions"] == {
        "contents": "read",
        "security-events": "write",
        "pull-requests": "write",
    }
    gh_setup_python = next(
        s for s in gh_job["steps"] if s.get("uses") == "actions/setup-python@v5"
    )
    assert gh_setup_python["with"]["cache"] == "pip"

    gitea_text = gitea_file.read_text(encoding="utf-8")
    assert "actions/upload-artifact@v4" in gitea_text
    assert "actions/upload-artifact@v3" not in gitea_text
    gitea_steps = parsed_workflows[gitea_file]["jobs"]["hardware-signoff"]["steps"]
    gitea_setup_python = next(
        s for s in gitea_steps if s.get("uses") == "actions/setup-python@v5"
    )
    assert gitea_setup_python["with"]["cache"] == "pip"


@pytest.mark.unit
def test_github_template_propagates_gate_failure() -> None:
    """A failing `ci run` must turn the GitHub job red.

    GitHub runs `run:` blocks with `bash -e`, so a bare `echo "exit_code=$?"` after the
    command never executes on failure and the enforce step would `exit` with an empty code.
    """
    wf = vcs_pkg.generate_ci_workflow_templates("github")[".github/workflows/eprjphys-ci.yml"]
    loaded = yaml.safe_load(wf)
    steps = loaded["jobs"]["hardware-signoff"]["steps"]
    run_step = next(s for s in steps if s.get("id") == "eprjphys_ci")
    script = run_step["run"]
    assert script.lstrip().startswith("set +e")
    assert 'echo "exit_code=$?"' not in script
    lines = [ln.strip() for ln in script.strip().splitlines()]
    verdict_idx = next(i for i, ln in enumerate(lines) if ln.startswith("eprjphys ci run"))
    capture_idx = lines.index("code=$?")
    assert capture_idx > verdict_idx
    assert lines[capture_idx - 1].endswith("--visual-diff")
    enforce = next(s for s in steps if s.get("name") == "Enforce Hardware CI Gate Exit Code")
    assert enforce["env"] == {"CI_EXIT_CODE": "${{ steps.eprjphys_ci.outputs.exit_code }}"}
    assert "${{" not in enforce["run"]
    assert 'exit "${CI_EXIT_CODE:-1}"' in enforce["run"]


@pytest.mark.integration
def test_mcp_tools_registered_and_legacy_manifest_preserved() -> None:
    client = McpSyncTestClient()
    tools = client.list_tools()
    assert {tool.name for tool in tools} == STANDARD_TOOL_NAMES
    names = [t.name for t in tools]
    for required_tool in (
        "eprjphys_vcs_status",
        "eprjphys_vcs_commit",
        "eprjphys_vcs_log",
        "eprjphys_vcs_diff",
        "eprjphys_vcs_lock",
        "eprjphys_vcs_unlock",
        "eprjphys_vcs_locks",
        "eprjphys_ci_run",
    ):
        assert required_tool in names
    assert "eprjphys_unsafe_check_eda_api" not in names


@pytest.mark.integration
@pytest.mark.e2e
def test_mcp_vcs_end_to_end_locks_commits_diff_and_ci(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    repo_dir = tmp_path / "hw_repo"
    repo_dir.mkdir()
    board = _write_board(repo_dir / "board.kicad_pcb", _KICAD_BASE)

    async def _run() -> None:
        async with open_mcp_session() as (session, _app):
            async def call_dict(name: str, args: dict[str, object]) -> dict[str, object]:
                res = await session.call_tool(name, args)
                payload = parse_call_tool_dict(res)
                spill_uri = payload.get("artifact_uri") or payload.get("resource_uri")
                if (
                    not res.is_error
                    and (payload.get("truncated") is True or payload.get("spilled") is True)
                    and isinstance(spill_uri, str)
                ):
                    art = await session.read_resource(spill_uri)
                    if art.contents:
                        txt = getattr(art.contents[0], "text", "")
                        if txt:
                            full_doc = json.loads(txt)
                            if isinstance(full_doc, dict):
                                return full_doc
                return payload

            # 1. Status before init
            st0 = await call_dict("eprjphys_vcs_status", {"repo_root": str(repo_dir)})
            assert st0["ok"] is True
            assert st0["initialized"] is False
            assert st0["state"] == "uninitialized"

            # 2. First commit with auto_init=True
            c1 = await call_dict(
                "eprjphys_vcs_commit",
                {
                    "repo_root": str(repo_dir),
                    "board_path": str(board),
                    "message": "rev1: baseline buck stage",
                    "author": "alice",
                    "auto_init": True,
                },
            )
            assert c1["ok"] is True
            assert c1["branch"] == "main"
            assert str(c1["board_ref"]).startswith("c_")
            assert "raw_blob" not in c1

            # 3. Acquire SVN-style lock as agent-a
            lk = await call_dict(
                "eprjphys_vcs_lock",
                {
                    "repo_root": str(repo_dir),
                    "target": "board.kicad_pcb",
                    "owner": "agent-a",
                    "reason": "optimize 3V3 trace",
                    "ttl_seconds": 1800,
                },
            )
            assert lk["ok"] is True
            lock_id = lk["lock"]["lock_id"]

            # Another owner is blocked on acquire & commit
            lk_conflict_raw = await session.call_tool(
                "eprjphys_vcs_lock",
                {
                    "repo_root": str(repo_dir),
                    "target": "board.kicad_pcb",
                    "owner": "agent-b",
                },
            )
            assert lk_conflict_raw.is_error is True
            lk_conflict = parse_call_tool_dict(lk_conflict_raw)
            assert lk_conflict["ok"] is False
            assert lk_conflict["error_code"] == "VCS_LOCK_CONFLICT"

            # Modify board and commit with lock_token
            _write_board(board, _KICAD_HEAD)
            st_mod = await call_dict(
                "eprjphys_vcs_status",
                {"repo_root": str(repo_dir), "board_path": str(board)},
            )
            assert st_mod["ok"] is True
            assert st_mod["state"] == "modified"
            assert len(st_mod["active_locks"]) == 1

            c2_blocked_raw = await session.call_tool(
                "eprjphys_vcs_commit",
                {
                    "repo_root": str(repo_dir),
                    "board_path": str(board),
                    "message": "unauthorized edit",
                    "owner": "agent-b",
                },
            )
            assert c2_blocked_raw.is_error is True
            c2_blocked = parse_call_tool_dict(c2_blocked_raw)
            assert c2_blocked["ok"] is False
            assert c2_blocked["error_code"] == "VCS_LOCK_CONFLICT"

            c2 = await call_dict(
                "eprjphys_vcs_commit",
                {
                    "repo_root": str(repo_dir),
                    "board_path": str(board),
                    "message": "rev2: reroute R1 and adjust 3V3 trace",
                    "author": "agent-a",
                    "owner": "agent-a",
                    "lock_token": lock_id,
                    "require_lock": True,
                },
            )
            assert c2["ok"] is True
            assert c2["parent_ids"] == [c1["commit_id"]]

            # Release lock
            rel = await call_dict(
                "eprjphys_vcs_unlock",
                {
                    "repo_root": str(repo_dir),
                    "target": "board.kicad_pcb",
                    "owner": "agent-a",
                    "lock_id": lock_id,
                },
            )
            assert rel["ok"] is True
            assert rel["released"] is True

            # 4. Semantic diff + physics attribution + offline 2D visual diff HTML
            out_html = tmp_path / "vdiff.html"
            out_md = tmp_path / "ecn.md"
            out_csv = tmp_path / "ecn.csv"
            diff_res = await call_dict(
                "eprjphys_vcs_diff",
                {
                    "base": "HEAD~1",
                    "head": "HEAD",
                    "repo_root": str(repo_dir),
                    "include_physics": True,
                    "out_html": str(out_html),
                    "out_md": str(out_md),
                    "out_csv": str(out_csv),
                    "limit": 10,
                },
            )
            assert diff_res["ok"] is True
            assert diff_res["summary"]["total_changes"] > 0
            assert "physics_summary" in diff_res
            assert out_html.is_file()
            html_text = out_html.read_text(encoding="utf-8")
            assert "http://" not in html_text
            assert "https://" not in html_text
            assert out_md.is_file()
            assert out_csv.is_file()

            # 5. Declarative CI signoff via MCP v2 tools/call
            ci_out = tmp_path / "ci_artifacts"
            strict_manifest = repo_dir / "eprjphys.yaml"
            strict_manifest.write_text(
                yaml.safe_dump(
                    {
                        "schema_version": "eprjphys/manifest/v1",
                        "project": {"name": "demo-board", "board": "board.kicad_pcb"},
                        "targets": {"physics-full": {"dx_mm": 1.0}},
                        "gates": {"max_critical_ecn": 5, "max_ir_drop_regression_mv": 500.0},
                        "constraints": {
                            "min_trace_width_mm": {"default": 0.15, "by_net": {"VDD_3V3": 0.5}},
                        },
                    }
                ),
                encoding="utf-8",
            )
            rpc_ci = await session.call_tool(
                "eprjphys_ci_run",
                {
                    "manifest_path": str(strict_manifest),
                    "target": "physics-full",
                    "repo_root": str(repo_dir),
                    "base_ref": "HEAD~1",
                    "commit_id": c2["commit_id"],
                    "out_dir": str(ci_out),
                    "write_visual_diff": True,
                },
            )
            assert rpc_ci.is_error is False
            ci_payload = parse_call_tool_dict(rpc_ci)
            assert ci_payload["ok"] is True
            assert ci_payload["exit_code"] == 1  # VDD_3V3 trace width 0.2 mm < 0.5 mm constraint
            assert ci_payload["passed"] is False
            assert any(
                f["rule_id"] == "CONSTRAINT_MIN_TRACE_WIDTH" and f.get("x_mm") is not None
                for f in ci_payload["top_findings"]
            )
            assert (ci_out / "ci-report.json").is_file()
            assert (ci_out / "ci-report.sarif.json").is_file()
            assert (ci_out / "ci-report.junit.xml").is_file()
            assert (ci_out / "pr-comment.md").is_file()
            assert (ci_out / "visual-diff.html").is_file()

            # 6. Log with CI badges and ledger tail
            log_res = await call_dict(
                "eprjphys_vcs_log",
                {"repo_root": str(repo_dir), "include_ledger": True, "limit": 10},
            )
            assert log_res["ok"] is True
            assert log_res["total_returned"] == 2
            assert log_res["commits"][0]["checks"].get("ci/physics-full") == "fail"
            assert len(log_res["ledger"]) >= 1

    anyio.run(_run)


@pytest.mark.e2e
def test_cli_vcs_full_workflow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo_dir = tmp_path / "cli_repo"
    repo_dir.mkdir()
    board = repo_dir / "mini.epro2"
    shutil.copy2(MINI_2LAYER, board)
    orig_sha = _sha256(board)

    # init (human + json)
    genesis_argv = ["vcs", "init", "--repo-root", str(repo_dir), "--branch", "main", "--json"]
    assert cli_main(genesis_argv) == 0
    init_data = json.loads(capsys.readouterr().out)
    assert init_data["initialized"] is True
    assert init_data["branch"] == "main"

    # lock -> locks -> commit with --require-lock -> unlock
    assert (
        cli_main(
            [
                "vcs", "lock",
                "mini.epro2",
                "--owner",
                "alice",
                "--reason",
                "initial commit",
                "--ttl",
                "600",
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 0
    )
    lock_data = json.loads(capsys.readouterr().out)
    lock_id = lock_data["lock_id"]

    assert cli_main(["vcs", "locks", "--repo-root", str(repo_dir), "--json"]) == 0
    locks_data = json.loads(capsys.readouterr().out)
    assert locks_data["count"] == 1

    assert (
        cli_main(
            [
                "vcs", "commit",
                str(board),
                "-m",
                "initial jlc mini board",
                "--author",
                "alice",
                "--owner",
                "alice",
                "--lock-token",
                lock_id,
                "--require-lock",
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 0
    )
    commit1 = json.loads(capsys.readouterr().out)
    assert commit1["source_sha256"] == orig_sha

    assert (
        cli_main(
            [
                "vcs", "unlock",
                "mini.epro2",
                "--owner",
                "alice",
                "--lock-id",
                lock_id,
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 0
    )
    unlock_data = json.loads(capsys.readouterr().out)
    assert unlock_data["released"] is True

    # status (human readable)
    assert cli_main(["vcs", "status", str(board), "--repo-root", str(repo_dir)]) == 0
    status_human = capsys.readouterr().out
    assert "State:  clean" in status_human

    # branch create + switch + list
    assert (
        cli_main(
            ["vcs", "branch", "exp/pdn", "--switch", "--repo-root", str(repo_dir), "--json"]
        )
        == 0
    )
    br_sw = json.loads(capsys.readouterr().out)
    assert br_sw["branch"] == "exp/pdn"

    assert cli_main(["vcs", "branch", "--repo-root", str(repo_dir), "--json"]) == 0
    br_list = json.loads(capsys.readouterr().out)
    assert {b["name"] for b in br_list["branches"]} == {"main", "exp/pdn"}

    # tag gate blocked without checks, allowed with audited waiver
    assert (
        cli_main(
            [
                "vcs", "tag",
                "v0.1.0",
                "--require-checks",
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 1
    )
    err_out = json.loads(capsys.readouterr().err)
    assert err_out["error_code"] == "VCS_TAG_GATE_FAILED"

    assert (
        cli_main(
            [
                "vcs", "tag",
                "v0.1.0",
                "--require-checks",
                "--waiver-reason",
                "prototype bringup",
                "--approved-by",
                "lead-ee",
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 0
    )
    tag_data = json.loads(capsys.readouterr().out)
    assert tag_data["name"] == "v0.1.0"
    assert tag_data["waiver"]["approved_by"] == "lead-ee"

    # log + checkout byte-exact verification
    timeline_argv = ["vcs", "log", "--repo-root", str(repo_dir), "--limit", "5", "--json"]
    assert cli_main(timeline_argv) == 0
    log_data = json.loads(capsys.readouterr().out)
    assert log_data["total_returned"] == 1
    assert "v0.1.0" in log_data["commits"][0]["tags"]

    restored = tmp_path / "restored.epro2"
    assert (
        cli_main(
            [
                "vcs", "checkout",
                "v0.1.0",
                "--out",
                str(restored),
                "--repo-root",
                str(repo_dir),
                "--json",
            ]
        )
        == 0
    )
    co_data = json.loads(capsys.readouterr().out)
    assert co_data["verified"] is True
    assert _sha256(restored) == orig_sha

    # retrieve refuses to overwrite an existing file without --force
    restored.write_bytes(b"user edits that must not be clobbered")
    retrieve_again = [
        "vcs", "checkout", "v0.1.0", "--out", str(restored), "--repo-root", str(repo_dir),
        "--json",
    ]
    assert cli_main(retrieve_again) == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error_type"] == "FileExistsError"
    assert "--force" in err["error"]
    assert restored.read_bytes() == b"user edits that must not be clobbered"
    assert cli_main([*retrieve_again, "--force"]) == 0
    capsys.readouterr()
    assert _sha256(restored) == orig_sha

    # vcs diff between files with HTML/MD/CSV output
    out_html = tmp_path / "cli_diff.html"
    out_md = tmp_path / "cli_diff.md"
    out_csv = tmp_path / "cli_diff.csv"
    assert (
        cli_main(
            [
                "vcs", "diff",
                str(board),
                str(restored),
                "--repo-root",
                str(repo_dir),
                "--out-html",
                str(out_html),
                "--out-md",
                str(out_md),
                "--out-csv",
                str(out_csv),
                "--json",
            ]
        )
        == 0
    )
    diff_data = json.loads(capsys.readouterr().out)
    assert diff_data["summary"]["total_changes"] == 0
    assert out_html.is_file()
    assert out_md.is_file()
    assert out_csv.is_file()

    # ledger
    assert cli_main(["vcs", "ledger", "--repo-root", str(repo_dir), "--json"]) == 0
    ledger_data = json.loads(capsys.readouterr().out)
    assert ledger_data["count"] == 0


@pytest.mark.e2e
def test_cli_ci_init_and_run_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj_dir = tmp_path / "ci_proj"
    proj_dir.mkdir()
    base_board = _write_board(proj_dir / "base.kicad_pcb", _KICAD_BASE)
    # Keep the power trace at its baseline width for the passing run. The
    # narrow variant trips both voltage-drop and minimum-width gates below.
    head_board = _write_board(
        proj_dir / "board.kicad_pcb", _KICAD_HEAD.replace("(width 0.2)", "(width 1.0)")
    )

    # 1. ci init scaffolds manifest + all provider workflows
    assert (
        cli_main(
            [
                "ci", "init",
                "--board-path",
                "board.kicad_pcb",
                "--name",
                "power-ctrl",
                "--provider",
                "all",
                "--out-dir",
                str(proj_dir),
                "--json",
            ]
        )
        == 0
    )
    init_res = json.loads(capsys.readouterr().out)
    assert set(init_res["written"]) == {
        "eprjphys.yaml",
        ".github/workflows/eprjphys-ci.yml",
        ".woodpecker.yml",
        ".gitea/workflows/eprjphys-ci.yml",
    }
    assert init_res["skipped"] == []

    # Re-run without --force skips existing files
    assert (
        cli_main(
            [
                "ci", "init",
                "--board-path",
                "board.kicad_pcb",
                "--provider",
                "github",
                "--out-dir",
                str(proj_dir),
                "--json",
            ]
        )
        == 0
    )
    skip_res = json.loads(capsys.readouterr().out)
    assert skip_res["written"] == []
    assert "eprjphys.yaml" in skip_res["skipped"]

    # 2. Passing CI run (exit code 0) with explicit SARIF, JUnit, PR comment, and visual diff
    pass_manifest = proj_dir / "pass.yaml"
    pass_manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": "eprjphys/manifest/v1",
                "project": {"name": "power-ctrl", "board": "board.kicad_pcb"},
                "targets": {"physics-full": {"dx_mm": 1.0}},
                "gates": {"max_critical_ecn": 10},
                "constraints": {"min_trace_width_mm": {"default": 0.1}},
            }
        ),
        encoding="utf-8",
    )
    sarif_p = tmp_path / "custom.sarif.json"
    junit_p = tmp_path / "custom.junit.xml"
    pr_p = tmp_path / "custom.pr.md"
    out_dir = tmp_path / "ci_out"

    rc_pass = cli_main(
        [
            "ci", "run",
            "--manifest",
            str(pass_manifest),
            "--target",
            "physics-full",
            "--base",
            str(base_board),
            "--out-dir",
            str(out_dir),
            "--visual-diff",
            "--sarif",
            str(sarif_p),
            "--junit",
            str(junit_p),
            "--pr-comment",
            str(pr_p),
            "--json",
        ]
    )
    pass_data = json.loads(capsys.readouterr().out)
    assert rc_pass == 0
    # The vias in these pads remain reportable even when no gate blocks CI.
    assert pass_data["status"] == "warn"
    assert sarif_p.is_file()
    sarif_doc = json.loads(sarif_p.read_text(encoding="utf-8"))
    assert sarif_doc["version"] == "2.1.0"
    assert any(
        result["ruleId"] == "LAY_VIA_IN_PAD" and result["level"] == "warning"
        for result in sarif_doc["runs"][0]["results"]
    )
    assert junit_p.is_file()
    ET.fromstring(junit_p.read_text(encoding="utf-8"))
    assert pr_p.is_file()
    assert "<!-- eprjphys-ci-report -->" in pr_p.read_text(encoding="utf-8")
    assert (out_dir / "visual-diff.html").is_file()

    # 3. Failing CI gate (exit code 1)
    _write_board(head_board, _KICAD_HEAD)
    fail_manifest = proj_dir / "fail.yaml"
    fail_manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": "eprjphys/manifest/v1",
                "project": {"name": "power-ctrl", "board": "board.kicad_pcb"},
                "targets": {"physics-full": {"dx_mm": 1.0}},
                "constraints": {"min_trace_width_mm": {"default": 0.5}},
            }
        ),
        encoding="utf-8",
    )
    rc_fail = cli_main(
        [
            "ci",
            "run",
            str(head_board),
            "--manifest",
            str(fail_manifest),
            "--base",
            str(base_board),
            "--target",
            "physics-full",
        ]
    )
    human_fail = capsys.readouterr().out
    assert rc_fail == 1
    assert "FAIL" in human_fail
    assert "CONSTRAINT_MIN_TRACE_WIDTH" in human_fail
    assert "GATE_IR_DROP_REGRESSION" in human_fail

    # 4. Configuration error (unknown target -> exit code 2)
    rc_err = cli_main(
        [
            "ci", "run",
            str(head_board),
            "--manifest",
            str(pass_manifest),
            "--target",
            "nonexistent-target",
            "--json",
        ]
    )
    err_data = json.loads(capsys.readouterr().out)
    assert rc_err == 2
    assert err_data["status"] == "error"


@pytest.mark.unit
def test_vcs_service_and_cli_security_and_ref_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression: `.eprjphys` output guard, diff CWD collision, unlock isolation, CLI guards."""
    from eprjphys.services import vcs_service

    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))

    # 1. validate_output_path blocks both .git and .eprjphys
    with pytest.raises(ValueError, match="\\.git|\\.eprjphys"):
        vcs_service.validate_output_path(
            str(tmp_path / ".eprjphys" / "diff.html"),
            allowed_suffixes=(".html",),
        )
    with pytest.raises(ValueError, match="\\.git|\\.eprjphys"):
        vcs_service.validate_output_path(
            str(tmp_path / ".git" / "diff.html"),
            allowed_suffixes=(".html",),
        )

    # 2. run_vcs_diff must not mistake a CWD directory named 'main' for a board file,
    #    and must resolve relative board paths inside repo_root even from another CWD.
    repo_dir = tmp_path / "diff_repo"
    repo_dir.mkdir()
    board = _write_board(repo_dir / "board.kicad_pcb", _KICAD_BASE)
    vcs_service.run_vcs_commit(
        board, "v1", repo_root=repo_dir, auto_init=True
    )
    _write_board(board, _KICAD_HEAD)

    cwd_dir = tmp_path / "other_cwd"
    (cwd_dir / "main").mkdir(parents=True)
    monkeypatch.chdir(cwd_dir)

    diff_out = vcs_service.run_vcs_diff("main", "board.kicad_pcb", repo_root=repo_dir)
    assert diff_out["summary"]["total_changes"] > 0

    # 3. run_vcs_lock("release") with unknown lock_id must not touch unrelated 'board' lock
    lk = vcs_service.run_vcs_lock("acquire", repo_root=repo_dir, target="board", owner="alice")
    assert lk["lock"]["target"] == "board"
    miss = vcs_service.run_vcs_lock(
        "release", repo_root=repo_dir, lock_id="nonexistent-lock-id", owner="bob"
    )
    assert miss["released"] is False
    assert miss["lock"] is None
    active = vcs_service.run_vcs_lock("list", repo_root=repo_dir)
    assert active["count"] == 1

    # 4. CLI vcs checkout rejects .git and .eprjphys paths
    assert (
        cli_main(
            [
                "vcs", "checkout", "HEAD",
                "--out", str(repo_dir / ".git" / "hooks" / "evil.kicad_pcb"),
                "--repo-root", str(repo_dir),
                "--json",
            ]
        )
        == 2
    )
    co_err = json.loads(capsys.readouterr().err)
    assert co_err["error_code"] == "INVALID_ARGUMENT"

    # 5. CLI vcs branch rejects --switch without a name and strips whitespace on branch names
    assert cli_main(["vcs", "branch", "--switch", "--repo-root", str(repo_dir), "--json"]) == 2
    br_err = json.loads(capsys.readouterr().err)
    assert br_err["error_code"] == "INVALID_ARGUMENT"

    assert (
        cli_main(["vcs", "branch", " main ", "--switch", "--repo-root", str(repo_dir), "--json"])
        == 0
    )
    sw_payload = json.loads(capsys.readouterr().out)
    assert sw_payload["branch"] == "main"

