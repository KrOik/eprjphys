"""MCP attribute selection runs before the byte budget and preserves full artifacts."""

import json

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import apply_payload_budget_guardrail
from eprjphys.mcp.result_detail import result_view


def test_mirror_both_channels_and_artifact():
    runtime = McpRuntimeContext(max_inline_chars=512)
    raw = {
        "ok": True,
        "filename": "PCB1.epro2",
        "board_ref": "c_example",
        "board_token": "b" * 64,
        "geometry_hash": "c" * 64,
        "board_path": "private/" * 30 + "PCB1.epro2",
        "repo_root": "private",
        "status": {
            "branch": "main",
            "head_commit_id": "123",
            "state": "metadata_only_change",
            "source_sha256": "a" * 64,
            "active_locks": [],
        },
    }
    tool = "eprjphys_workbench_sync"
    result, artifact = apply_payload_budget_guardrail(runtime, tool, raw)
    assert artifact is None
    assert json.loads(result.content[0].text) == result.structured_content
    assert result.structured_content["board_token"] == raw["board_token"]
    assert "repo_root" not in result.structured_content
    assert "board_path" not in result.structured_content
    assert "source_sha256" not in result.structured_content["status"]
    for companion in (
        "eprjphys_workbench_workspace",
        "eprjphys_workbench_current",
        "eprjphys_workbench_drc",
        "eprjphys_workbench_history",
    ):
        comp_view = result_view(companion, {**raw, "id": "rpc_1"}, "compact")
        assert comp_view["board_token"] == raw["board_token"]
        assert "id" not in comp_view or companion not in {
            "eprjphys_workbench_current",
            "eprjphys_workbench_drc",
        }
    full, artifact = apply_payload_budget_guardrail(runtime, tool, raw, response_detail="full")
    assert full.structured_content["truncated"] and runtime.artifacts.get_payload(artifact) == raw
    raw["warnings"] = ["review" * 100]
    _, artifact = apply_payload_budget_guardrail(runtime, tool, raw)
    assert runtime.artifacts.get_payload(artifact) == raw


def test_commit_pages_keep_navigation_and_failed_checks():
    row = dict(commit_id="abc", checks={"drc": "fail"}, tags=[], source_sha256="a" * 64)
    page = dict(ok=True, nextCursor="next", commits=[row])
    tool = "eprjphys_vcs_log"
    compact = result_view(tool, page, "compact")
    assert compact["nextCursor"] == "next"
    assert compact["commits"] == [dict(commit_id="abc", checks={"drc": "fail"})]
    assert result_view(tool, page, "full") == page


def test_gate_integrity_failure_retains_evidence():
    raw = dict(
        ok=True,
        passed=False,
        source_sha256="b" * 64,
        source_integrity_verified=False,
        exit_code=2,
        recording_error="record failed",
        duration_ms=34,
    )
    tool = "eprjphys_ci_run"
    brief = result_view(tool, raw, "compact")
    assert brief == {k: v for k, v in raw.items() if k != "duration_ms"}
    raw["source_integrity_verified"] = True
    assert "source_sha256" not in result_view(tool, raw, "compact")
    assert result_view(tool, raw, "full") == raw
