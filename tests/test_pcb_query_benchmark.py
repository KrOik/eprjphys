"""The query benchmark distinguishes input token share from request hit frequency."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.mcp import project_cache

_BENCH = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_pcb_queries.py"
_HEADER = "session,status,input_tokens,cache_read_tokens,cache_write_tokens,served_model\n"


def test_offline_reuse_check_omits_board_data(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    try:
        result = runpy.run_path(str(_BENCH))["probe"](None, None, None, None)
        tools = result["tool_manifests"]
        assert tools["pcb-probes"]["count"] == 3
        assert tools["pcb-probes"]["bytes"] < tools["standard"]["bytes"] * 0.15
        skill = result["skill_context"]
        assert skill["entry"]["bytes"] < 25000
        assert skill["entry"]["bytes"] < skill["all_files"]["bytes"] * 0.15
        assert skill["files"] == 1 + len(skill["entry_plus_workflow"])
        for guide in ("pcb-queries", "pad-measurements", "fixed-port-dc", "post-edit-review"):
            selected = skill["entry_plus_workflow"][guide]["bytes"]
            assert skill["entry"]["bytes"] < selected < skill["all_files"]["bytes"] / 2
        medians = result["median_body"]
        assert medians["changes"]["bytes"] < medians["compact"]["bytes"] * 0.6
        for name, prefix in result["common_prefix"].items():
            assert 300 < prefix["bytes"] < medians[name]["bytes"]
        assert result["project_cache"]["measurement_hits"] == 2 * result["trials"]
        assert result["project_cache"]["measurement_misses"] == result["trials"]
        assert all(label not in json.dumps(result) for label in ("C18", "U1.", "board_ref"))
    finally:
        project_cache.clear_projects()
        reset_default_tracker()


def test_feature_benchmark_projects_a_physical_window(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    pages = runpy.run_path(str(_BENCH))["pages"]
    try:
        measure = pages(view="features", bbox_mm=[20, 6, 26, 10], kinds=["via", "track"], limit=4)
        assert measure["rows"] > 4
        assert measure["selected"]["body_bytes"] < measure["resume"]["body_bytes"]
        assert measure["selected"]["max_body_bytes"] <= 4096
        tracks = pages(
            view="features",
            bbox_mm=[20, 6, 26, 10],
            layer="Bottom Layer",
            net="3V3",
            kinds=["track"],
            columns=["index", "width_mm"],
        )
        assert tracks["rows"] == 5
        with pytest.raises(ValueError, match="bbox-mm"):
            pages(view="features")
        with pytest.raises(ValueError, match="features"):
            pages(view="pads", kinds=["via"])
    finally:
        project_cache.clear_projects()
        reset_default_tracker()


def test_column_readback_of_a_stored_rotation(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    evidence = runpy.run_path(str(_BENCH))["evidence"]
    try:
        result = evidence()
        assert result["rows"] == 48
        plain, selected = result["original"], result["selected"]
        assert selected["requests"] < plain["requests"]
        assert selected["body_bytes"] < plain["body_bytes"] / 2
        assert selected["max_body_bytes"] <= 4096
        assert all(
            term not in json.dumps(result)
            for term in ("U1", "3V3", "board_ref", "artifact_uri", "artifact_id")
        )
        with pytest.raises(ValueError, match="budget"):
            evidence(max_pages=1)
        with pytest.raises(ValueError, match="ref"):
            evidence(board="test.epro2")
    finally:
        project_cache.clear_projects()
        reset_default_tracker()


@pytest.mark.parametrize("view", ["pins", "pads"])
def test_directory_benchmark_verifies_streamed_rows_without_private_values(
    tmp_path, monkeypatch, view
):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    pages = runpy.run_path(str(_BENCH))["pages"]
    try:
        result = pages(view=view, ref="U1", limit=5)
        assert result["rows"] == 48
        assert all(result[k]["requests"] == 10 for k in ("repeat", "resume", "selected"))
        assert result["selected"]["body_bytes"] < result["resume"]["body_bytes"]
        assert result["resume"]["argument_bytes"] < result["repeat"]["argument_bytes"]
        assert result["resume"]["body_bytes"] <= result["repeat"]["body_bytes"]
        assert all(
            term not in json.dumps(result) for term in ("U1", "3V3", "board_ref", "nextCursor")
        )
        with pytest.raises(ValueError, match="budget"):
            pages(view=view, ref="U1", limit=1, max_pages=2)
        with pytest.raises(ValueError, match="column"):
            pages(view=view, columns=["not_real"])
    finally:
        project_cache.clear_projects()
        reset_default_tracker()


def test_batch_verifies_all_pad_rows_and_keeps_changed_trial_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    batch = runpy.run_path(str(_BENCH))["batch"]
    try:
        data = batch(verify_all=True)
        assert data["parts"] == 32 and data["pads"] > 100
        assert data["evidence"]["rows"] == data["pads"]
        assert data["evidence"]["max_body_bytes"] <= 4096
        trials = data["trials"]
        assert 4096 >= trials["compact"]["body_bytes"] > trials["changes"]["body_bytes"]
        assert trials["full"]["body_bytes"] > 512 * 1024
        cache = data["project_cache"]
        assert cache["measurement_hits"] == cache["measurement_misses"] == 2
        assert cache["measurement_compressed"] == 2 and cache["measurement_oversize"] == 0
        assert all(
            s not in json.dumps(data)
            for s in ("eprjphys_demo", "3V3", "U1", "artifact_uri", "board_ref", "sha256")
        )
        check = batch(parts=1, limit=1)
        assert check["evidence"]["rows"] == 3 < check["pads"]
        with pytest.raises(ValueError, match="page budget"):
            batch(parts=1, max_pages=1)
        for bad in [dict(parts=33), dict(parts=0), dict(limit=201), dict(max_pages=0)]:
            with pytest.raises(ValueError):
                batch(**bad)
    finally:
        project_cache.clear_projects()
        reset_default_tracker()


def test_usage_pools_inputs_and_separates_per_session_warmup_retries_and_reads(tmp_path):
    usage = runpy.run_path(str(_BENCH))["usage"]
    a, b = tmp_path / "one.csv", tmp_path / "two.csv"
    a.write_text(
        _HEADER + "private,200,500,0,0,m\nprivate,502,0,0,0,m\nprivate,200,5,90,5,m\n",
        encoding="utf-8-sig",
    )
    b.write_text(_HEADER + "other,200,20,300,0,m\nother,200,50,0,0,m\n", encoding="utf8")
    data = usage([a, b], skip_requests=1)
    assert data["successful_requests"] == 2 and data["excluded_non_200"] == 1
    assert data["requests_with_cache_reads"] == 1
    assert data["request_cache_hit_pct"] == 50
    assert data["total_input_tokens"] == 150 and data["cache_read_share_pct"] == 60
    assert "private" not in json.dumps(data)
    with pytest.raises(ValueError, match="distinct"):
        usage([a, a])
    with pytest.raises(ValueError, match="warm-up"):
        usage([a], skip_requests=2)
    b.write_text(_HEADER + "one,200,10,0,0,m\ntwo,200,1,9,0,m\n", encoding="utf8")
    with pytest.raises(ValueError, match="distinct"):
        usage([b])
    b.write_text(_HEADER + "new,200,1,2,0,x\n", encoding="utf8")
    with pytest.raises(ValueError, match="model"):
        usage([a, b])
    b.write_text(_HEADER + "other,200,,20,10,m\n", encoding="utf8")
    with pytest.raises(ValueError, match="integer"):
        usage([b])
