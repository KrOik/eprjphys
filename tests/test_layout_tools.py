"""Exercise the public workflow on saved projects, not mocked solver reports."""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import open_mcp_session
from eprjphys.cli.main import main
from eprjphys.mcp.project_cache import read_project
from eprjphys.services.layout_tools import placement_options, route_style


def _board(path, *, routed=True, locked=False, net="DATA"):
    items = []
    for ref, x in (("R1", 5), ("J1", 12)):
        lock = "(locked yes)" if ref == "R1" and locked else ""
        items.append(f"""
        (footprint "Contact" (layer "F.Cu") {lock} (at {x} 5)
         (uuid "{ref}-id") (property "Reference" "{ref}")
         (fp_rect (start -1 -2) (end 1 2) (layer "F.Fab"))
         (fp_rect (start -1.1 -2.1) (end 1.1 2.1) (layer "F.CrtYd"))
         (pad "1" smd rect (at 0 -1) (size 1 1) (layers "F.Cu") (net "{net}"))
         (pad "2" smd rect (at 0 1) (size 1 1) (layers "F.Cu") (net "CLK")))""")
    if routed:
        items.append(f"""
         (segment (start 5 4) (end 5.2 4) (width 0.3) (layer "F.Cu") (net "{net}"))
         (segment (start 5.2 4) (end 12 4) (width 0.3) (layer "F.Cu") (net "{net}"))
         (segment (start 5 6) (end 12 6) (width 0.3) (layer "F.Cu") (net "CLK"))""")
    path.write_text(
        f"""(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
        (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))
                        (layer "B.Cu" (type "copper") (thickness 0.035))))
        (gr_rect (start 0 0) (end 18 12) (layer "Edge.Cuts"))
        {"".join(items)})""",
        encoding="utf-8",
    )
    return path


def _cli(capsys, command, file, *flags):
    assert main(["board", command, str(file), *flags]) == 0
    return json.loads(capsys.readouterr().out)


def test_board_inspect_starts_in_fresh_process(tmp_path):
    # Importing the MCP server in conftest first used to mask a services/routers cycle.
    path = _board(tmp_path / "fresh.kicad_pcb")
    output = subprocess.run(
        [sys.executable, "-m", "eprjphys", "board", "inspect", str(path), "--view", "pads"],
        cwd=tmp_path,
        env=dict(
            os.environ,
            PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
            PYTHONUTF8="1",
            EPRJPHYS_HOME=str(tmp_path / "state"),
            DO_NOT_TRACK="1",
        ),
        capture_output=True,
        timeout=60,
        encoding="utf-8",
    )
    assert output.returncode == 0, output.stderr
    report = json.loads(output.stdout)
    assert report["summary"]["physical_land_count"] == len(report["rows"]) == 4


def test_deleting_routes_cannot_win_style_review(tmp_path, capsys):
    original = _board(tmp_path / "a.kicad_pcb")
    stripped = _board(tmp_path / "b.kicad_pcb", routed=False)
    report = _cli(capsys, "route-style", stripped, "--before-board", str(original), "--limit", "0")
    assert report["metrics"]["line_count"] == 0
    comparison = report["comparison"]
    assert comparison["delta_by_kind"]["fragment"] == -1
    assert comparison["more_disconnected_nets"] == ["CLK", "DATA"]
    assert comparison["current_dfm"]["open_groups"] == {"CLK": 2, "DATA": 2}
    assert comparison["action"] == "review_regression"
    assert "passed" not in report
    changed = _board(tmp_path / "c.kicad_pcb", net="OTHER")
    with pytest.raises(ValueError, match="Incompatible"):
        route_style(read_project(changed), before_board_path=original)
    with pytest.raises(ValueError, match="before_board_path"):
        route_style(read_project(changed), before_pcb_index=1)


def test_rotation_respects_native_lock_and_requires_pcb_selection(tmp_path):
    a = _board(tmp_path / "a.kicad_pcb", locked=True)
    _board(tmp_path / "b.kicad_pcb", routed=False)
    for analyze, kwargs in [(placement_options, {"ref": "R1"}), (route_style, {})]:
        with pytest.raises(ValueError, match="pcb_index"):
            analyze(read_project(tmp_path), **kwargs)
    at = placement_options(read_project(tmp_path, 1), ref="R1")
    assert at["locked"] is True and at["status"] == "blocked"
    assert at["suggested_rotate_deg"] is None
    assert at["options"] == placement_options(read_project(a), ref="R1")["options"]
    assert route_style(read_project(tmp_path, 2))["metrics"]["line_count"] == 0


def test_layout_evaluation_uses_real_output_not_claims(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_layout_skill as evaluate

    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("Test", encoding="utf-8")
    before = _board(tmp_path / "original.kicad_pcb", locked=True)
    first = _board(tmp_path / "first.kicad_pcb", locked=True)
    second = _board(tmp_path / "second.kicad_pcb", routed=False, net="CHANGED")
    second.write_text(second.read_text("utf-8").replace("(at 5 5)", "(at 6 5)"), encoding="utf-8")
    inputs = [
        str(before),
        "--trial",
        "a",
        str(skill),
        str(first),
        "--trial",
        "b",
        str(skill),
        str(second),
    ]
    assert evaluate.main(["--source", *inputs]) == 0
    evidence = json.loads(capsys.readouterr().out)
    a, b = evidence["trials"]
    assert a["violated"] == [] and a["open_net_count"] == 0
    assert {"fixed_poses", "pad_nets", "locks_preserved"} <= set(b["violated"])
    assert b["open_net_count"] == 2 and b["native_drc"] == "not_run"
    assert a["skill_sha256"] == b["skill_sha256"]
    assert not a["guard_failures"] and "open_nets" in b["guard_failures"]
    assert evaluate.main(["--enforce", "--source", *inputs]) == 1
    capsys.readouterr()
    assert evaluate.main(["--task", "placement", "--source", *inputs]) == 0
    alternate = json.loads(capsys.readouterr().out)
    assert "placement_changed_routing" in alternate["trials"][1]["guard_failures"]
    assert "open_nets" not in alternate["trials"][1]["guard_failures"]
    assert (
        evaluate.main(
            [
                "--source",
                str(before),
                "--task",
                "review",
                "--enforce",
                "--trial",
                "untouched",
                str(skill),
                str(before),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["trials"][0]["guard_failures"] == []
    (skill / "board.md").write_text("Changed", encoding="utf-8")
    assert a["skill_sha256"] != evaluate.skill_digest(skill)
    with pytest.raises(SystemExit):
        evaluate.main(["--source-sha256", "0" * 64, "--source", *inputs])


def test_evaluation_checks_non_board_data_even_when_circuit_is_identical(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_layout_skill as evaluate

    demo = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    original = evaluate._read(demo)
    assert evaluate._invariants(original, original, set())["other_project_data"]
    changed = tmp_path / "changed.epro2"
    with zipfile.ZipFile(demo) as z, zipfile.ZipFile(changed, "x") as out:
        for member in z.infolist():
            raw = z.read(member)
            if member.filename.endswith(".epru"):
                raw = raw.replace(b'"uuid":"sym1"', b'"uuid":"sym2"')
            out.writestr(member, raw)
    results = evaluate._invariants(original, evaluate._read(changed), set())
    assert results["components"] and results["pad_nets"] and not results["other_project_data"]


@pytest.mark.integration
@pytest.mark.anyio
async def test_layout_copy_is_a_pinned_new_file_on_the_write_lane(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    src = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    frozen = src.read_bytes()
    plan = tmp_path / "layout.json"
    target = tmp_path / "cli.epro2"
    digest = route_style(read_project(src), limit=0)["source_sha256"]
    assert digest == hashlib.sha256(frozen).hexdigest()
    steps = {
        "source_sha256": digest,
        "moves": [dict(ref="L1", x_mm=7.62, y_mm=10.16, angle_deg=90)],
    }
    plan.write_text(json.dumps(steps), encoding="utf-8-sig")
    assert main(["board", "layout-copy", str(src), "--plan", str(plan), "-o", str(target)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["output_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert receipt["verified"] is True and receipt["native_drc"] == "not_run"
    assert receipt["local_review"]["current_dfm"]["errors_by_code"]
    assert receipt["counts"] == dict(moves=1, lines=0, vias=0, fills=0)
    copy = tmp_path / "mcp.epro2"
    name = "eprjphys_board_layout_copy"
    args = dict(board_path=str(src), plan_path=str(plan), output_path=str(copy))
    async with open_mcp_session(dynamic_toolsets=True) as (client, _):

        async def dispatch(lane, **changes):
            return await client.call_tool(
                "eprjphys_kit_" + lane, {"name": name, "arguments": {**args, **changes}}
            )

        assert (await dispatch("read")).is_error and not copy.exists()
        assert (
            await dispatch("write", output_path=str(tmp_path.parent / "outside.epro2"))
        ).is_error
        plan.write_text(json.dumps({**steps, "source_sha256": "0" * 64}), encoding="utf-8")
        assert (await dispatch("write")).is_error and not copy.exists()
        plan.write_text('{"moves": [],' + json.dumps(steps)[1:], encoding="utf-8")
        assert (await dispatch("write")).is_error and not copy.exists()
        plan.write_text(json.dumps(steps), encoding="utf-8")
        response = await dispatch("write")
        assert not response.is_error, response.content
        assert response.structured_content["local_review"] == receipt["local_review"]
        assert (
            response.structured_content["output_sha256"]
            == hashlib.sha256(copy.read_bytes()).hexdigest()
        )
        assert (await dispatch("write")).is_error
        assert copy.read_bytes() == target.read_bytes()
        assert src.read_bytes() == frozen


@pytest.mark.integration
@pytest.mark.anyio
async def test_validate_reports_real_vias_and_new_format_faults_in_cli_and_mcp(tmp_path, capsys):
    demo = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    bad = tmp_path / "via.epro2"
    with zipfile.ZipFile(demo) as z, zipfile.ZipFile(bad, "x") as out:
        for member in z.infolist():
            raw = z.read(member)
            out.writestr(member, raw.replace(b'"viaType":"NORMAL"', b'"viaType":"THROUGH"'))
    assert main(["board", "validate", str(bad)]) != 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["physical_counts"]["routing_vias"] == 1
    assert not cli["valid_parse"]
    assert any(f["code"] == "INVALID_VIA_TYPE" for f in cli["format_audit"]["findings"])
    async with open_mcp_session() as (client, _):
        response = await client.call_tool(
            "eprjphys_board_validate", dict(board_path=str(bad), include_image=False)
        )
        assert not response.is_error
        for key in ("physical_counts", "format_audit", "valid_parse"):
            assert cli[key] == response.structured_content[key]


def test_route_review_rejects_stale_and_changed_boundaries(tmp_path):
    source = _board(tmp_path / "a.kicad_pcb")
    trial = _board(tmp_path / "b.kicad_pcb")
    project = read_project(trial)
    route_style(project)
    trial.write_text(trial.read_text("utf-8").replace("(end 18 12)", "(end 19 12)"), "utf-8")
    with pytest.raises(ValueError, match="changed"):
        route_style(project)
    with pytest.raises(ValueError, match="Incompatible"):
        route_style(read_project(trial), before_board_path=source)


@pytest.mark.integration
@pytest.mark.anyio
async def test_read_only_tools_match_cli_and_reject_stale_handles(tmp_path, capsys):
    board = _board(tmp_path / "local.kicad_pcb", routed=False)
    original = board.read_bytes()
    cli = _cli(
        capsys,
        "placement-options",
        board,
        "--ref",
        "R1",
        "--center-mm",
        "7",
        "-5",
        "--pair",
        "R1.1",
        "J1.1",
    )
    async with open_mcp_session(dynamic_toolsets=True) as (client, _):

        async def call(name, **args):
            return await client.call_tool(
                "eprjphys_kit_read", {"name": "eprjphys_board_" + name, "arguments": args}
            )

        response = await call(
            "placement_options",
            board_path=str(board),
            ref="R1",
            center_mm=[7, -5],
            pairs=[dict(from_pad="R1.1", to_pad="J1.1")],
        )
        assert not response.is_error, response.content
        data = response.structured_content
        assert data["options"] == cli["options"]
        assert data["board_revision"] == cli["board_revision"]
        assert data["endpoints"][0]["status"] == "explicit"
        ref = data["board_ref"]
        response = await call("route_style", board_ref=ref, limit=0, before_board_path=str(board))
        assert not response.is_error, response.content
        compared = _cli(capsys, "route-style", board, "--limit", "0", "--before-board", str(board))
        assert response.structured_content["comparison"] == compared["comparison"]
        for kwargs in ({"limit": -1}, {"fragment_mm": 0}, {"diagonal_mm": True}):
            assert (await call("route_style", board_ref=ref, **kwargs)).is_error
        assert board.read_bytes() == original
        _board(board)
        stale = await call("route_style", board_ref=ref)
        assert stale.is_error and stale.structured_content["error_code"] == "HANDLE_CONFLICT"


@pytest.mark.integration
@pytest.mark.anyio
async def test_recovery_does_not_sign_off_or_mutate_evidence(tmp_path, capsys):
    board = _board(tmp_path / "trial.kicad_pcb")
    previous = _cli(capsys, "layout-audit", board)
    report = tmp_path / "baseline.json"
    report.write_text(json.dumps(previous), encoding="utf-8")
    args = ["--baseline", str(report), "--drc-count", "3", "--drc-count", "3", "--drc-count", "3"]
    now = _cli(capsys, "layout-audit", board, *args)
    assert now["recovery"]["action"] == "revisit_placement"
    assert now["native_drc"] == previous["native_drc"] == {"status": "unchecked"}
    assert json.loads(report.read_text("utf-8")) == previous
    async with open_mcp_session() as (client, _):
        tool = "eprjphys_board_layout_audit"
        args = {"board_path": str(board), "baseline": str(report)}
        response = await client.call_tool(tool, {**args, "drc_counts": [3, 3, 3]})
        assert not response.is_error, response.content
        assert response.structured_content["recovery"] == now["recovery"]
        for counts in ([True], [-1], [3.5], [], [1] * 33):
            assert (await client.call_tool(tool, {**args, "drc_counts": counts})).is_error
