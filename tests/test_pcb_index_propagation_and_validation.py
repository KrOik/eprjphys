"""Tests for end-to-end `pcb_index` propagation and unified 1-based bridge validation."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest

from eprjphys import pipeline
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError
from eprjphys.orchestration import stitching as stitching_mod
from eprjphys.patching.models import PatchKind
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.intent_service import (
    mint_runtime_board_ref,
    mint_runtime_patch_refs,
    run_intent_amend,
    run_intent_glance,
)
from eprjphys.services.remedy_service import (
    run_remedy_meander,
    run_remedy_outcome,
    run_remedy_stitch,
    run_remedy_whatif,
)
from helpers.bridge_http import post_json as _post_json
from helpers.bridge_http import serve_bridge
from test_remedy_patch_ref_and_pcb_index import _write_distinct_epcb2


def _make_dual_board_dir(
    root: Path,
    *,
    board1_title: str = "board_one",
    board1_net: str = "+3V3",
    board2_title: str = "board_two",
    board2_net: str = "+5V_SUB",
    board2_trace_width_mil: int = 20,
) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    b1 = _write_distinct_epcb2(
        root / "01_main.epcb2",
        title=board1_title,
        net_name=board1_net,
        trace_width_mil=20,
    )
    b2 = _write_distinct_epcb2(
        root / "02_sub.epcb2",
        title=board2_title,
        net_name=board2_net,
        trace_width_mil=board2_trace_width_mil,
    )
    return root, b1, b2


def _make_dual_board_epro2(tmp_path: Path) -> Path:
    dual_dir, b1, b2 = _make_dual_board_dir(tmp_path / "archive_src")
    archive = tmp_path / "dual_board.epro2"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(b1, "PCB/01_main.epcb2")
        zf.write(b2, "PCB/02_sub.epcb2")
    assert dual_dir.is_dir()
    return archive


def test_remedy_stitch_propagates_pcb_index_dry_run_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run_remedy_stitch` loads board #2 in dry-run and targets board #2 (or blocks) on apply."""
    dual_dir, _b1, b2 = _make_dual_board_dir(tmp_path / "dual_stitch")
    runtime = McpRuntimeContext()

    # 1. Dry-run planning with pcb_index=2 loads board_two and mints matching board_ref.
    dry = run_remedy_stitch(
        board_path=dual_dir,
        pcb_index=2,
        apply=False,
        runtime=runtime,
    )
    assert dry["ok"] is True
    assert dry["board"] == "board_two"
    b_rec = runtime.handles.resolve(dry["board_ref"], expected_prefix="c")
    assert b_rec.payload["pcb_index"] == 2
    assert b_rec.payload["board_name"] == "board_two"

    # 2. Native apply with pcb_index=2 on a multi-PCB directory targets 02_sub.epcb2.
    captured: dict[str, Any] = {}

    class _FakeLcedaAdapter:
        def __init__(self, *, client: Any, project_path: Path, epcb2_path: Path, **_kw: Any):
            captured["project_path"] = project_path
            captured["epcb2_path"] = epcb2_path

        def apply_batch_patches_with_prune(self, patches: Any) -> dict[str, Any]:
            captured["patch_count"] = len(patches)
            return {"status": "no_changes", "applied": 0}

        def close(self) -> None:
            captured["closed"] = True

    monkeypatch.setattr(stitching_mod, "LcedaCliAdapter", _FakeLcedaAdapter)

    applied = run_remedy_stitch(
        board_path=dual_dir,
        pcb_index=2,
        apply=True,
        runtime=runtime,
    )
    assert applied["ok"] is True
    assert applied["board"] == "board_two"
    assert applied["retry_safe"] is False
    assert captured["epcb2_path"] == b2.resolve()
    assert captured["closed"] is True

    # 3. Native apply without pcb_index on a multi-PCB directory blocks with a clear error.
    with pytest.raises(ValueError, match="multi-board"):
        run_remedy_stitch(board_path=dual_dir, apply=True, runtime=runtime)

    # 4. Native apply on a multi-PCB .epro2 archive blocks even when pcb_index=2 is provided.
    archive = _make_dual_board_epro2(tmp_path / "archive_case")
    with pytest.raises(ValueError, match="multi-board"):
        run_remedy_stitch(board_path=archive, pcb_index=2, apply=True, runtime=runtime)


def test_remedy_whatif_propagates_pcb_index_and_reconciles_patch_refs(tmp_path: Path) -> None:
    """`run_remedy_whatif` evaluates board #2, infers pcb_index from patch_refs, and rejects conflicts."""
    dual_dir, _b1, _b2 = _make_dual_board_dir(tmp_path / "dual_whatif")
    runtime = McpRuntimeContext()

    via_candidate = {
        "x_mm": 5.0,
        "y_mm": 2.5,
        "drill_mm": 0.3,
        "pad_mm": 0.6,
        "net": "+5V_SUB",
        "start_layer": "TopLayer",
        "end_layer": "BottomLayer",
    }

    # 1. Explicit pcb_index=2 evaluates board_two and mints board_ref with pcb_index=2.
    res = run_remedy_whatif(
        board_path=dual_dir,
        pcb_index=2,
        net="+5V_SUB",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        candidate_vias=[via_candidate],
        runtime=runtime,
    )
    assert res["ok"] is True
    assert res["board_name"] == "board_two"
    assert res["net"] == "+5V_SUB"
    b_rec = runtime.handles.resolve(res["board_ref"], expected_prefix="c")
    assert b_rec.payload["pcb_index"] == 2

    # 2. patch_ref bound to pcb_index=2 infers board #2 when called without explicit pcb_index.
    p_ref_2 = mint_runtime_patch_refs(
        runtime,
        res["board_ref"],
        [
            {
                "patch_id": "sub-via-1",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+5V_SUB",
                "layer": "TopLayer->BottomLayer",
                "params": {
                    "x_mm": 5.0,
                    "y_mm": 2.5,
                    "drill_mm": 0.3,
                    "pad_mm": 0.6,
                    "start_layer": "TopLayer",
                    "end_layer": "BottomLayer",
                },
            }
        ],
        board_path=dual_dir,
        analysis_net="+5V_SUB",
    )[0]

    inferred = run_remedy_whatif(
        patch_refs=[p_ref_2],
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        runtime=runtime,
    )
    assert inferred["ok"] is True
    assert inferred["board_name"] == "board_two"
    assert inferred["net"] == "+5V_SUB"
    inferred_rec = runtime.handles.resolve(inferred["board_ref"], expected_prefix="c")
    assert inferred_rec.payload["pcb_index"] == 2

    # 3. Conflicting explicit pcb_index=1 with patch_ref bound to pcb_index=2 fails with HANDLE_CONFLICT.
    with pytest.raises(McpToolError) as exc_conflict:
        run_remedy_whatif(
            patch_refs=[p_ref_2],
            pcb_index=1,
            source_refs=["J1"],
            sink_refs=["U1"],
            current_a=2.0,
            runtime=runtime,
        )
    assert exc_conflict.value.error_code == "HANDLE_CONFLICT"
    assert (exc_conflict.value.details or {}).get("reason") == "pcb_index_conflict"
    assert (exc_conflict.value.details or {}).get("handle_pcb_index") == 2
    assert (exc_conflict.value.details or {}).get("provided_pcb_index") == 1

    # 4. Two patch_refs from different boards (pcb_index=1 vs pcb_index=2) fail with HANDLE_CONFLICT.
    ref_1 = mint_runtime_board_ref(runtime, dual_dir, pcb_index=1, board_name="board_one")
    p_ref_1 = mint_runtime_patch_refs(
        runtime,
        ref_1,
        [
            {
                "patch_id": "main-via-1",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+5V_SUB",
                "layer": "TopLayer->BottomLayer",
                "params": {"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
            }
        ],
        board_path=dual_dir,
        analysis_net="+5V_SUB",
    )[0]
    with pytest.raises(McpToolError) as exc_cross_patch:
        run_remedy_whatif(
            patch_refs=[p_ref_1, p_ref_2],
            source_refs=["J1"],
            sink_refs=["U1"],
            current_a=2.0,
            runtime=runtime,
        )
    assert exc_cross_patch.value.error_code == "HANDLE_CONFLICT"
    assert (exc_cross_patch.value.details or {}).get("reason") == "pcb_index_conflict"


def test_remedy_outcome_propagates_pcb_index_to_baseline_recheck_and_html_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run_remedy_outcome` passes resolved pcb_index to baseline, recheck, and HTML fallback."""
    before_dir, _, _ = _make_dual_board_dir(tmp_path / "dual_before", board2_trace_width_mil=20)
    after_dir, _, _ = _make_dual_board_dir(tmp_path / "dual_after", board2_trace_width_mil=35)
    runtime = McpRuntimeContext()

    # 1. End-to-end call with explicit pcb_index=2 evaluates board_two on both sides.
    res = run_remedy_outcome(
        before_board_path=before_dir,
        after_board_path=after_dir,
        pcb_index=2,
        net="+5V_SUB",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        runtime=runtime,
    )
    assert res["ok"] is True
    assert res["board_name"] == "board_two"
    assert res["target_net"] == "+5V_SUB"

    # 2. Board handles bound to pcb_index=2 propagate to baseline, recheck, and HTML fallback.
    before_ref = mint_runtime_board_ref(runtime, before_dir, pcb_index=2, board_name="board_two")
    after_ref = mint_runtime_board_ref(runtime, after_dir, pcb_index=2, board_name="board_two")

    seen_analysis_pcb_indices: list[int | None] = []
    seen_recheck_pcb_indices: list[int | None] = []
    real_run_board_analysis = pipeline.run_board_analysis
    real_run_recheck = pipeline.run_recheck

    def _spy_analysis(*args: Any, **kwargs: Any) -> Any:
        seen_analysis_pcb_indices.append(kwargs.get("pcb_index"))
        return real_run_board_analysis(*args, **kwargs)

    def _spy_recheck(*args: Any, **kwargs: Any) -> Any:
        seen_recheck_pcb_indices.append(kwargs.get("pcb_index"))
        real_res = real_run_recheck(*args, **kwargs)
        # Return a plain dict so `after_bundle` is None and HTML fallback runs.
        return real_res.to_dict()

    monkeypatch.setattr(pipeline, "run_board_analysis", _spy_analysis)
    monkeypatch.setattr(pipeline, "run_recheck", _spy_recheck)
    monkeypatch.setattr(pipeline, "render_comparison_html", lambda *a, **k: "<html>ok</html>")

    out_html = tmp_path / "compare_board2.html"
    res_html = run_remedy_outcome(
        before_board_ref=before_ref,
        after_board_ref=after_ref,
        output_html=out_html,
        net="+5V_SUB",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        runtime=runtime,
    )
    assert res_html["ok"] is True
    assert res_html["board_name"] == "board_two"
    assert out_html.is_file()
    # Baseline, recheck, and HTML fallback calls all received pcb_index=2.
    assert seen_analysis_pcb_indices == [2, 2, 2]
    assert seen_recheck_pcb_indices == [2]


def test_remedy_meander_passes_pcb_index_to_cached_loader_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run_remedy_meander` passes resolved pcb_index to `load_board_cached` when no live digest exists."""
    dual_dir, _, _ = _make_dual_board_dir(tmp_path / "dual_meander")
    runtime = McpRuntimeContext()

    seen_calls: list[tuple[Path, int | None]] = []
    real_load_cached = pipeline.load_board_cached

    def _spy_load_cached(path: Path | str, *, force_refresh: bool = False, pcb_index: int | None = None):
        seen_calls.append((Path(path).resolve(), pcb_index))
        return real_load_cached(path, force_refresh=force_refresh, pcb_index=pcb_index)

    from eprjphys.services import route_dispatch

    monkeypatch.setattr(route_dispatch, "snapshot_digest", lambda _path: None)
    monkeypatch.setattr(pipeline, "load_board_cached", _spy_load_cached)

    res = run_remedy_meander(
        {
            "board_path": str(dual_dir),
            "pcb_index": 2,
            "nets": ["+5V_SUB"],
        },
        runtime=runtime,
    )
    assert res["ok"] is True
    assert seen_calls == [(dual_dir.resolve(), 2)]
    b_rec = runtime.handles.resolve(res["board_ref"], expected_prefix="c")
    assert b_rec.payload["pcb_index"] == 2
    assert b_rec.payload["board_name"] == "board_two"


def test_intent_glance_and_amend_load_selected_pcb_from_board_ref_and_pcb_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`run_intent_glance` and `run_intent_amend` load board #2 instead of silently loading board #1."""
    dual_dir, _, _ = _make_dual_board_dir(tmp_path / "dual_intent")
    runtime = McpRuntimeContext()
    ref_board2 = mint_runtime_board_ref(runtime, dual_dir, pcb_index=2, board_name="board_two")

    # 1. run_intent_glance with board_ref bound to pcb_index=2 drafts rails from board #2 (+5V_SUB).
    glance = run_intent_glance(board_ref=ref_board2, runtime=runtime)
    assert glance["ok"] is True
    rail_nets = [r["net"] for r in glance["intent"].get("rails", [])]
    assert "+5V_SUB" in rail_nets
    assert "+3V3" not in rail_nets
    g_rec = runtime.handles.resolve(glance["board_ref"], expected_prefix="c")
    assert g_rec.payload["pcb_index"] == 2
    assert g_rec.payload["board_name"] == "board_two"

    # 2. run_intent_amend with board_ref bound to pcb_index=2 passes board #2 to save_intent.
    seen_boards: list[str] = []
    real_save_intent = pipeline.save_intent

    def _spy_save_intent(data: Any, path: Path, *, board: Any = None, **kwargs: Any) -> Any:
        if board is not None:
            seen_boards.append(board.name)
        return real_save_intent(data, path, board=board, **kwargs)

    monkeypatch.setattr(pipeline, "save_intent", _spy_save_intent)

    out_yaml = tmp_path / "board2_intent.yaml"
    amend = run_intent_amend(
        {
            "schema_version": "0.1",
            "ambient_temp_c": 25.0,
            "ground_nets": ["GND"],
            "rails": [
                {
                    "net": "+5V_SUB",
                    "voltage_v": 5.0,
                    "source_refs": ["J1"],
                    "load_refs": ["U1"],
                    "current_a": 1.5,
                }
            ],
            "devices": [],
        },
        out_yaml,
        board_ref=ref_board2,
        runtime=runtime,
    )
    assert amend["ok"] is True
    assert out_yaml.is_file()
    assert seen_boards == ["board_two"]
    a_rec = runtime.handles.resolve(amend["board_ref"], expected_prefix="c")
    assert a_rec.payload["pcb_index"] == 2
    assert a_rec.payload["board_name"] == "board_two"

    # 3. Explicit pcb_index=2 with board_path also loads board #2.
    glance_explicit = run_intent_glance(board_path=dual_dir, pcb_index=2, runtime=runtime)
    explicit_nets = [r["net"] for r in glance_explicit["intent"].get("rails", [])]
    assert "+5V_SUB" in explicit_nets
    assert "+3V3" not in explicit_nets


@pytest.mark.integration
@pytest.mark.parametrize("bad_value", [0, -1, True, False, "2", 1.5])
def test_bridge_vcs_ci_run_rejects_invalid_pcb_index_before_board_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_value: Any
) -> None:
    """`/api/v1/ci/run` rejects pcb_index < 1, booleans, and non-integers at parse time."""
    from eprjphys.vcs import ci_runner

    def _forbid_board_load(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("VCS CI board loading must not be invoked on invalid pcb_index")

    monkeypatch.setattr(ci_runner, "load_board", _forbid_board_load)
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")

    dual_dir, _, _ = _make_dual_board_dir(tmp_path / "dual_vcs")
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        status, body = _post_json(
            f"{base_url}/api/v1/ci/run",
            {"board_path": str(dual_dir), "pcb_index": bad_value},
        )
        assert status == 400, (bad_value, body)
        err_msg = str(body.get("error", {}).get("message", "") or body.get("error", ""))
        assert "pcb_index" in err_msg
        assert ">= 1" in err_msg
