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


def test_signal_waveform_result_view_modes_and_artifact_preservation():
    raw = {
        "ok": True,
        "board": "demo.epro2",
        "study": "waveform",
        "max_lane_scd21_db": -31.2,
        "lanes": [
            {
                "nets": ["USB_DP", "USB_DM"],
                "verdict": "PASS",
                "tests": {"eye_height": True},
                "warnings": [],
                "mixed_mode": {"scd21_db": -31.2, "scd21_pass": True},
                "eye": {
                    "height_mv": 320.0,
                    "width_ui": 0.75,
                    "width_ps": 1500.0,
                    "high_mv": [200.0] * 65,
                    "low_mv": [-200.0] * 65,
                    "traces_mv": [[100.0] * 65 for _ in range(24)],
                },
                "tdr": {
                    "launch_ps": 100.0,
                    "flight_ps": 250.0,
                    "precursor_ratio": 0.001,
                    "time_ps": [1.0] * 100,
                    "rho": [0.0] * 100,
                    "z_ohm": [90.0] * 100,
                    "step": [0.5] * 100,
                },
                "equalization": {
                    "mode": "auto",
                    "applied": False,
                    "before": {
                        "height_mv": 310.0,
                        "pda": {
                            "height_mv": 310.0,
                            "high_mv": [155.0] * 65,
                            "low_mv": [-155.0] * 65,
                        },
                        "statistical_eye": {
                            "height_mv": 305.0,
                            "high_mv": [152.5] * 65,
                            "low_mv": [-152.5] * 65,
                        },
                    },
                    "after": {
                        "height_mv": 310.0,
                        "pda": {
                            "height_mv": 310.0,
                            "high_mv": [155.0] * 65,
                            "low_mv": [-155.0] * 65,
                        },
                        "statistical_eye": {
                            "height_mv": 305.0,
                            "high_mv": [152.5] * 65,
                            "low_mv": [-152.5] * 65,
                        },
                    },
                },
            }
        ],
    }
    tool = "eprjphys_signal_waveform"

    compact = result_view(tool, raw, "compact")
    assert compact is not raw
    c_lane = compact["lanes"][0]
    assert c_lane["eye"] == {"height_mv": 320.0, "width_ui": 0.75, "width_ps": 1500.0}
    assert c_lane["tdr"] == {"launch_ps": 100.0, "flight_ps": 250.0, "precursor_ratio": 0.001}
    assert c_lane["equalization"]["after"]["pda"] == {"height_mv": 310.0}
    assert c_lane["equalization"]["after"]["statistical_eye"] == {"height_mv": 305.0}
    assert c_lane["mixed_mode"] == {"scd21_db": -31.2, "scd21_pass": True}
    assert compact["max_lane_scd21_db"] == -31.2

    standard = result_view(tool, raw, "standard")
    s_lane = standard["lanes"][0]
    assert "traces_mv" not in s_lane["eye"]
    assert len(s_lane["eye"]["high_mv"]) == 65
    assert len(s_lane["tdr"]["time_ps"]) == 100

    # Full mode and input payload remain completely untouched.
    assert result_view(tool, raw, "full") is raw
    assert len(raw["lanes"][0]["eye"]["traces_mv"]) == 24
    assert len(raw["lanes"][0]["tdr"]["time_ps"]) == 100

    # Middleware returns inline in compact mode, and preserves full raw payload on spill.
    runtime = McpRuntimeContext(max_inline_chars=2048)
    inline_res, inline_art = apply_payload_budget_guardrail(runtime, tool, raw)
    assert inline_art is None
    assert inline_res.structured_content == compact

    full_res, full_art = apply_payload_budget_guardrail(
        runtime, tool, raw, response_detail="full"
    )
    assert full_art is not None
    assert full_res.structured_content["truncated"] is True
    assert runtime.artifacts.get_payload(full_art) == raw

