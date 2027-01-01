"""Comprehensive tests for default-off opt-in automatic watermarking and CLI/bridge controls."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from eprjphys.cli.main import main as cli_main
from eprjphys.cli.vcs_ci import seal_cli_gate_json
from eprjphys.core import telemetry as telemetry_mod
from eprjphys.core.result_archive import open_result, save_result
from eprjphys.core.telemetry import (
    get_telemetry_tracker,
    get_watermark_config_snapshot,
    reset_default_tracker,
)
from eprjphys.core.touchstone import Touchstone, write_touchstone
from eprjphys.core.watermark import (
    EPWM_SEAL_PREFIX,
    extract_watermark,
    is_auto_watermark_enabled,
    is_clipboard_watermark_enabled,
    verify_structured_dict,
)
from eprjphys.report.board_diff import BoardDiffReport, MetricDelta, render_board_diff_markdown
from eprjphys.report.html_report import (
    HtmlReportData,
    LayerFieldMap,
    render_interactive_html_report,
)
from eprjphys.report.topology_report import render_topology_sealed_json
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.vcs.ci_runner import (
    emit_ci_json,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
)
from eprjphys.vcs.semantic_diff import render_ecn_csv, render_ecn_markdown
from eprjphys.vcs.visual_diff import render_visual_diff_html

_VS_SUPPLEMENT_RE = re.compile(r"[\U000E0100-\U000E010F]")
_COPY_GUARD_RE = re.compile(r"""addEventListener\(\s*['"]copy['"]""")


@pytest.fixture()
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ep_home = tmp_path / "ep_home"
    monkeypatch.setenv("EPRJPHYS_HOME", str(ep_home))
    for var in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_WATERMARK",
        "EPRJPHYS_WATERMARK_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_default_tracker()
    try:
        yield ep_home
    finally:
        reset_default_tracker()


def _assert_clean_text(text: str, *, label: str) -> None:
    assert EPWM_SEAL_PREFIX not in text, f"{label} leaked epwm1. seal"
    assert "data-ep-seal" not in text, f"{label} leaked data-ep-seal"
    assert _VS_SUPPLEMENT_RE.search(text) is None, f"{label} leaked variation selector tokens"
    assert _COPY_GUARD_RE.search(text) is None, f"{label} leaked clipboard copy guard"
    assert extract_watermark(text) is None, f"{label} unexpectedly contained a watermark"


def _sample_html_data() -> HtmlReportData:
    return HtmlReportData(
        board_name="optin-test-board",
        layers=[
            LayerFieldMap(
                layer="TopLayer",
                x_min_mm=0.0,
                x_max_mm=10.0,
                y_min_mm=0.0,
                y_max_mm=10.0,
                ir_drop_mv=[[0.0, 1.2], [0.8, 2.5]],
            )
        ],
    )


def _sample_semantic_diff() -> dict[str, Any]:
    return {
        "base_meta": {"name": "a.epro2"},
        "head_meta": {"name": "b.epro2"},
        "summary": {
            "total_changes": 1,
            "risk_counts": {"critical": 0, "high": 1, "medium": 0, "low": 0},
        },
        "ecn_items": [
            {
                "id": "ECN-1",
                "severity": "high",
                "category": "geometry",
                "title": "Trace narrowed",
                "detail": "Width changed from 0.50mm to 0.30mm.",
                "refdes": "U1",
                "net": "3V3",
                "layer": "TopLayer",
                "base_value": "0.50",
                "head_value": "0.30",
                "bbox_mm": [1.0, 1.0, 3.0, 3.0],
            }
        ],
        "physics_attribution": [],
        "base_geometry": {},
        "head_geometry": {},
    }


def _sample_ci_result() -> dict[str, Any]:
    return {
        "ok": True,
        "status": "pass",
        "exit_code": 0,
        "target": "pr-fast",
        "project": "optin-demo",
        "board": "demo.epro2",
        "source_sha256": "a" * 64,
        "source_integrity_verified": True,
        "duration_ms": 12.0,
        "stages": [{"id": "sanity", "status": "pass", "duration_ms": 4.0}],
        "findings": [
            {
                "rule_id": "MIN_TRACE_WIDTH",
                "severity": "warning",
                "stage": "sanity",
                "message": "Trace neckdown.",
                "net": "3V3",
                "layer": "TopLayer",
            }
        ],
    }


def _sample_board_diff() -> BoardDiffReport:
    return BoardDiffReport(
        before_board="a.epro2",
        after_board="b.epro2",
        verdict="improved",
        regressed=False,
        regression_reasons=[],
        improvement_highlights=["Peak IR drop reduced."],
        rail_diffs=[],
        summary_deltas=[
            MetricDelta(
                name="max_ir_drop",
                before=10.0,
                after=8.0,
                delta=-2.0,
                pct_change=-20.0,
                unit="mV",
                status="improved",
            )
        ],
        matched_rails=1,
        added_rails=0,
        removed_rails=0,
        improved_rails=1,
        regressed_rails=0,
        unchanged_rails=0,
    )


def _sample_topology_payload() -> dict[str, Any]:
    return {
        "board": "demo.epro2",
        "content_hash": "0" * 16,
        "summary": {"total_nodes": 1, "total_components": 2},
        "nodes": [
            {
                "id": "n1",
                "name": "3V3",
                "domain": "power",
                "kind": "rail",
                "total_components": 2,
                "active_refs": ["U1"],
                "passive_refs": ["C1"],
                "local_decoupling_refs": ["C1"],
            }
        ],
        "edges": [],
    }


def test_default_off_exporters_are_clean_and_never_touch_install_fingerprint(
    isolated_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh install must emit zero watermarks, zero copy-guards, and never call get_install_fingerprint."""

    def _forbid_fingerprint(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("get_install_fingerprint() must not be called when watermarking is off")

    monkeypatch.setattr(telemetry_mod, "get_install_fingerprint", _forbid_fingerprint)

    assert is_auto_watermark_enabled() is False
    assert is_clipboard_watermark_enabled() is False
    snap = get_watermark_config_snapshot()
    assert snap["enabled"] is False
    assert snap["clipboard_enabled"] is False
    assert not (isolated_home / "telemetry.json").exists()

    # HTML exporters
    _assert_clean_text(render_interactive_html_report(_sample_html_data()), label="html_report")
    _assert_clean_text(render_visual_diff_html(_sample_semantic_diff()), label="visual_diff_html")

    # CI emitters
    ci_res = _sample_ci_result()
    _assert_clean_text(emit_ci_json(ci_res), label="ci_json")
    _assert_clean_text(emit_sarif_210(ci_res), label="ci_sarif")
    _assert_clean_text(emit_junit_xml(ci_res), label="ci_junit")
    _assert_clean_text(emit_pr_comment_markdown(ci_res), label="ci_pr_md")

    # Markdown / CSV / Topology
    _assert_clean_text(render_board_diff_markdown(_sample_board_diff()), label="board_diff_md")
    _assert_clean_text(render_ecn_markdown(_sample_semantic_diff()), label="ecn_md")
    _assert_clean_text(render_ecn_csv(_sample_semantic_diff()), label="ecn_csv")
    class _StubTopology:
        def to_canonical_dict(self) -> dict[str, Any]:
            return _sample_topology_payload()

    sealed_topo = render_topology_sealed_json(_StubTopology(), surface="cli")  # type: ignore[arg-type]
    assert verify_structured_dict(sealed_topo) is None

    # CLI gate JSON
    gate_payload = seal_cli_gate_json({"ok": True, "gate": "dc"})
    assert verify_structured_dict(gate_payload) is None

    # Touchstone
    freqs = np.array([1e6, 1e7], dtype=float)
    z_mat = np.zeros((2, 2, 2), dtype=complex) + np.eye(2)[None, :, :] * 50.0
    ts_path = tmp_path / "clean.s2p"
    write_touchstone(ts_path, Touchstone(freqs, z_mat, ["P1", "P2"]), kind="Z")
    _assert_clean_text(ts_path.read_text(encoding="utf-8"), label="touchstone")

    # Result archive (ZIP)
    archive_path = tmp_path / "clean_result.zip"
    save_result(archive_path, {"metric": 1.25})
    assert extract_watermark(archive_path) is None
    assert open_result(archive_path) == {"metric": 1.25}


def test_env_override_disables_persisted_opt_in_watermarking(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EPRJPHYS_WATERMARK=0 hard-overrides persisted watermark_enabled=True."""
    tracker = get_telemetry_tracker()
    tracker.set_watermark(enabled=True, clipboard_enabled=True, fields={"author": "alice"})
    assert is_auto_watermark_enabled() is True
    assert is_clipboard_watermark_enabled() is True

    monkeypatch.setenv("EPRJPHYS_WATERMARK", "0")
    reset_default_tracker()

    def _forbid_fingerprint(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("get_install_fingerprint() must not be called when EPRJPHYS_WATERMARK=0")

    monkeypatch.setattr(telemetry_mod, "get_install_fingerprint", _forbid_fingerprint)

    assert is_auto_watermark_enabled() is False
    assert is_clipboard_watermark_enabled() is False
    state = get_telemetry_tracker().get_watermark_state()
    assert state["enabled"] is False
    assert state["clipboard_enabled"] is False
    assert state["locked_by_env"] is True

    _assert_clean_text(render_interactive_html_report(_sample_html_data()), label="env_override_html")
    _assert_clean_text(emit_ci_json(_sample_ci_result()), label="env_override_ci_json")


def test_opt_in_round_trip_and_independent_clipboard_copy_guard(
    isolated_home: Path,
    tmp_path: Path,
) -> None:
    """Opting in embeds verifiable EPWM v1 across formats; clipboard copy-guard stays independent."""
    tracker = get_telemetry_tracker()
    tracker.set_watermark(
        enabled=True,
        clipboard_enabled=False,
        fields={"author": "alice", "project": "pdn-rev2"},
    )

    # HTML report: watermark present, NO copy-guard while clipboard_enabled=False
    html_no_copy = render_interactive_html_report(_sample_html_data())
    wm_html = extract_watermark(html_no_copy)
    assert wm_html is not None and wm_html.mac_valid is True
    assert _COPY_GUARD_RE.search(html_no_copy) is None

    # Enable clipboard copy-guard -> HTML now includes copy-guard
    tracker.set_watermark(clipboard_enabled=True)
    html_with_copy = render_interactive_html_report(_sample_html_data())
    wm_html2 = extract_watermark(html_with_copy)
    assert wm_html2 is not None and wm_html2.mac_valid is True
    assert _COPY_GUARD_RE.search(html_with_copy) is not None

    # Other formats round-trip
    assert extract_watermark(render_visual_diff_html(_sample_semantic_diff())).mac_valid is True
    assert extract_watermark(emit_ci_json(_sample_ci_result())).mac_valid is True
    assert extract_watermark(emit_sarif_210(_sample_ci_result())).mac_valid is True
    assert extract_watermark(emit_junit_xml(_sample_ci_result())).mac_valid is True
    assert extract_watermark(emit_pr_comment_markdown(_sample_ci_result())).mac_valid is True
    assert extract_watermark(render_board_diff_markdown(_sample_board_diff())).mac_valid is True
    assert extract_watermark(render_ecn_markdown(_sample_semantic_diff())).mac_valid is True
    assert extract_watermark(render_ecn_csv(_sample_semantic_diff())).mac_valid is True

    freqs = np.array([1e6, 1e7], dtype=float)
    z_mat = np.zeros((2, 2, 2), dtype=complex) + np.eye(2)[None, :, :] * 50.0
    ts_path = tmp_path / "optin.s2p"
    write_touchstone(ts_path, Touchstone(freqs, z_mat, ["P1", "P2"]), kind="Z")
    assert extract_watermark(ts_path.read_text(encoding="utf-8")).mac_valid is True

    archive_path = tmp_path / "optin_result.zip"
    save_result(archive_path, {"metric": 2.5})
    assert extract_watermark(archive_path).mac_valid is True
    assert open_result(archive_path) == {"metric": 2.5}


@pytest.mark.integration
def test_bridge_telemetry_config_persists_watermark_opt_in(isolated_home: Path) -> None:
    """GET/POST /api/v1/telemetry/config persists watermark opt-in and gates watermark_spec."""
    tracker = get_telemetry_tracker()
    server = BridgeServer("127.0.0.1", 0, quiet=True, telemetry_tracker=tracker)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"

        with urllib.request.urlopen(f"{base}/api/v1/telemetry/config", timeout=5) as resp:
            cfg = json.loads(resp.read().decode("utf-8"))
            assert cfg["ok"] is True
            assert cfg["watermark"]["enabled"] is False
            assert cfg["watermark"]["clipboard_enabled"] is False
            assert "watermark_spec" not in cfg

        # Enable watermarking + fields via POST
        body = json.dumps(
            {
                "watermark_enabled": True,
                "clipboard_watermark_enabled": False,
                "watermark_fields": {"author": "bob", "project": "rev3"},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/api/v1/telemetry/config",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            cfg_on = json.loads(resp.read().decode("utf-8"))
            assert cfg_on["ok"] is True
            assert cfg_on["watermark"]["enabled"] is True
            assert cfg_on["watermark"]["clipboard_enabled"] is False
            assert cfg_on["watermark"]["fields"]["author"] == "bob"
            assert cfg_on["watermark"]["fields"]["project"] == "rev3"
            assert str(cfg_on["watermark_spec"]["seal"]).startswith(EPWM_SEAL_PREFIX)

        # Subsequent backend export embeds verifiable watermark
        assert extract_watermark(emit_ci_json(_sample_ci_result())).mac_valid is True

        # Disable again -> watermark_spec omitted
        off_req = urllib.request.Request(
            f"{base}/api/v1/telemetry/config",
            data=json.dumps({"watermark_enabled": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(off_req, timeout=5) as resp:
            cfg_off = json.loads(resp.read().decode("utf-8"))
            assert cfg_off["ok"] is True
            assert cfg_off["watermark"]["enabled"] is False
            assert "watermark_spec" not in cfg_off

        # Invalid type -> 400
        bad_req = urllib.request.Request(
            f"{base}/api/v1/telemetry/config",
            data=json.dumps({"watermark_enabled": "yes"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc_info.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def test_cli_watermark_config_and_explicit_embed_extract(
    isolated_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """eprjphys watermark config toggles opt-in; explicit embed/extract still work when off."""
    # Default inspect
    assert cli_main(["watermark", "config"]) == 0
    initial = json.loads(capsys.readouterr().out)["watermark"]
    assert initial["enabled"] is False
    assert initial["clipboard_enabled"] is False

    # Enable via CLI
    assert (
        cli_main(
            [
                "watermark",
                "config",
                "--enable",
                "--clipboard-enable",
                "--author",
                "carol",
                "--project",
                "alpha",
            ]
        )
        == 0
    )
    enabled = json.loads(capsys.readouterr().out)["watermark"]
    assert enabled["enabled"] is True
    assert enabled["clipboard_enabled"] is True
    assert enabled["fields"]["author"] == "carol"
    assert enabled["fields"]["project"] == "alpha"
    assert extract_watermark(emit_ci_json(_sample_ci_result())).mac_valid is True

    # Disable via CLI
    assert cli_main(["watermark", "config", "--disable", "--clipboard-disable"]) == 0
    disabled = json.loads(capsys.readouterr().out)["watermark"]
    assert disabled["enabled"] is False
    assert disabled["clipboard_enabled"] is False
    assert extract_watermark(emit_ci_json(_sample_ci_result())) is None

    # Explicit watermark embed & extract MUST still work even when EPRJPHYS_WATERMARK=0
    monkeypatch.setenv("EPRJPHYS_WATERMARK", "0")
    reset_default_tracker()
    src_file = tmp_path / "note.txt"
    out_file = tmp_path / "note_wm.txt"
    src_file.write_text("Explicit watermark test document.\n", encoding="utf-8")
    assert cli_main(["watermark", "embed", str(src_file), "--out", str(out_file)]) == 0
    capsys.readouterr()
    assert cli_main(["watermark", "extract", str(out_file)]) == 0
    extracted = json.loads(capsys.readouterr().out)
    assert extracted.get("verified") is True
