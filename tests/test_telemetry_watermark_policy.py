"""Automated CI policy guard for EprjPhys telemetry and EPWM v1 implicit watermarking.

Checks the internal policy in `docs/telemetry-and-watermark-policy.md` and user-facing
privacy controls documented in the README.
"""

from __future__ import annotations

import ast
import csv
import importlib.util
import io
import json
import re
import threading
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import McpSyncTestClient
from eprjphys import naming
from eprjphys.cli.main import main as cli_main
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.watermark import (
    EPWM_DIST_SEAL_PLACEHOLDER,
    EPWM_SEAL_PREFIX,
    SCREEN_TILE_SIZE,
    extract_watermark,
    strip_text_watermark,
    verify_structured_dict,
)
from eprjphys.report.board_diff import BoardDiffReport, MetricDelta, render_board_diff_markdown
from eprjphys.report.html_report import (
    HtmlReportData,
    LayerFieldMap,
    render_interactive_html_report,
)
from eprjphys.server import build_info
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.vcs.ci_runner import (
    PR_COMMENT_MARKER,
    emit_ci_json,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
)
from eprjphys.vcs.semantic_diff import render_ecn_csv, render_ecn_markdown
from eprjphys.vcs.visual_diff import render_visual_diff_html

REPO_ROOT = Path(__file__).resolve().parents[1]

_URL_RE = re.compile(r"https?://[^\s\"'<>()]+", re.IGNORECASE)
_LOCALHOST_URL_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/.*)?$",
    re.IGNORECASE,
)

_FORBIDDEN_NUITKA_ROOT_MODULES: frozenset[str] = frozenset(
    {
        "PIL",
        "cv2",
        "matplotlib",
        "tkinter",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "scipy",
    }
)
_UPPER_LAYERS: frozenset[str] = frozenset(
    {"adapters", "solvers", "patching", "report", "vcs", "server", "mcp", "cli"}
)


def _find_external_urls(text: str) -> list[str]:
    return [url for url in _URL_RE.findall(text) if not _LOCALHOST_URL_RE.match(url)]


def _load_script_module(rel_path: str) -> Any:
    script_path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(script_path.stem, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _collect_imported_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


@pytest.fixture()
def isolated_telemetry_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Path]:
    """Isolate `EPRJPHYS_HOME` and telemetry/watermark env vars for smoke checks."""
    ep_home = tmp_path / "eprjphys_home"
    monkeypatch.setenv("EPRJPHYS_HOME", str(ep_home))
    for var in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
        "EPRJPHYS_WATERMARK_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_default_tracker()
    try:
        yield ep_home
    finally:
        reset_default_tracker()


# ---------------------------------------------------------------------------
# 1. Policy, Third-Party Attribution & Layout Allowlist Contract
# ---------------------------------------------------------------------------


def test_third_party_notices_covers_all_adopted_upstreams() -> None:
    notices_path = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
    assert notices_path.is_file(), "THIRD_PARTY_NOTICES.md must exist at repo root"
    text = notices_path.read_text(encoding="utf-8")

    required_upstreams = (
        "https://github.com/guofei9987/blind_watermark",
        "https://github.com/ShieldMnt/invisible-watermark",
        "https://github.com/guofei9987/text_blind_watermark",
        "https://github.com/KuroLabs/stegcloak",
        "https://github.com/zhensherlock/watermark-js-plus",
        "https://github.com/PostHog/posthog-python",
        "https://github.com/PostHog/posthog-js-lite",
        "https://github.com/umami-software/umami",
        "https://github.com/open-telemetry/opentelemetry-python",
    )
    for url in required_upstreams:
        assert url in text, f"Missing required upstream attribution URL in notices: {url}"

    assert "MIT License" in text
    assert "Apache License" in text
    assert "Version 2.0, January 2004" in text


def test_readme_documents_privacy_controls() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for token in ("watermark", "telemetry", "DO_NOT_TRACK=1", "EPRJPHYS_TELEMETRY=0"):
        assert token in readme
    guide = "docs/guide/rules/telemetry-settings.md"
    assert f"]({guide})" in readme
    assert (REPO_ROOT / guide).is_file()


def test_readme_links_to_contributing_guide() -> None:
    assert (REPO_ROOT / "CONTRIBUTING.md").is_file()
    assert "](CONTRIBUTING.md)" in (REPO_ROOT / "README.md").read_text(encoding="utf-8")


def test_check_layout_allowlists_third_party_notices_and_contributing() -> None:
    layout_mod = _load_script_module("scripts/check_layout.py")
    assert "THIRD_PARTY_NOTICES.md" in layout_mod.ROOT_FILES
    assert "CONTRIBUTING.md" in layout_mod.ROOT_FILES


# ---------------------------------------------------------------------------
# 2. Naming, CLI & MCP Telemetry Contract
# ---------------------------------------------------------------------------


def test_naming_registers_watermark_and_telemetry_domains_and_commands() -> None:
    assert "watermark" in naming.DOMAINS
    assert "telemetry" in naming.DOMAINS

    cmd_map = {(cmd.domain, cmd.action): cmd for cmd in naming.COMMANDS}
    expected_surfaces = {
        ("watermark", "embed"): frozenset({"cli", "mcp"}),
        ("watermark", "extract"): frozenset({"cli", "mcp"}),
        ("watermark", "config"): frozenset({"cli"}),
        ("telemetry", "summary"): frozenset({"cli", "mcp"}),
        ("telemetry", "privacy"): frozenset({"cli", "mcp"}),
        ("telemetry", "flush"): frozenset({"cli"}),
        ("telemetry", "export"): frozenset({"cli"}),
        ("telemetry", "purge"): frozenset({"cli"}),
    }
    for key, surfaces in expected_surfaces.items():
        assert key in cmd_map, f"Missing canonical command {key} in naming.COMMANDS"
        assert cmd_map[key].surfaces == surfaces


@pytest.mark.integration
def test_cli_and_mcp_telemetry_hooks_emit_events_and_honor_opt_out(
    isolated_telemetry_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_src = (REPO_ROOT / "src" / "eprjphys" / "cli" / "main.py").read_text(encoding="utf-8")
    mcp_mw_src = (REPO_ROOT / "src" / "eprjphys" / "mcp" / "middleware.py").read_text(
        encoding="utf-8"
    )

    assert '"cli.command"' in cli_src and "get_telemetry_tracker" in cli_src
    assert '"mcp.tool_call"' in mcp_mw_src and "telemetry_tracker" in mcp_mw_src
    client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    visible_tools = {t.name for t in client.list_tools()}
    for tool_name in (
        "eprjphys_watermark_embed",
        "eprjphys_watermark_extract",
        "eprjphys_telemetry_summary",
        "eprjphys_telemetry_privacy",
    ):
        assert tool_name in visible_tools, f"Missing MCP tool registration: {tool_name}"

    # Clean install defaults to opt-in (disabled): zero events recorded before explicit enable.
    assert get_telemetry_tracker().is_enabled is False
    assert cli_main(["kit", "info"]) == 0
    capsys.readouterr()
    assert get_telemetry_tracker().export_dossier().get("recent_events", []) == []

    # Opt in explicitly: CLI and MCP emit cli.command / mcp.tool_call into isolated home.
    assert cli_main(["telemetry", "privacy", "--enable"]) == 0
    capsys.readouterr()
    rc = cli_main(["kit", "info"])
    capsys.readouterr()
    assert rc == 0

    mcp_res = client.call_dict("eprjphys_telemetry_summary", {})
    assert mcp_res.get("ok") is True

    dossier = get_telemetry_tracker().export_dossier()
    event_names = [ev.get("event") for ev in dossier.get("recent_events", [])]
    assert "cli.command" in event_names
    assert "mcp.tool_call" in event_names

    # Verify DO_NOT_TRACK=1 suppresses both CLI and MCP telemetry immediately.
    before_count = len(dossier.get("recent_events", []))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    assert cli_main(["kit", "info"]) == 0
    capsys.readouterr()
    dnt_client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    assert dnt_client.call_dict("eprjphys_telemetry_summary", {}).get("ok") is True
    assert len(get_telemetry_tracker().export_dossier().get("recent_events", [])) == before_count

    # Verify EPRJPHYS_TELEMETRY=0 suppresses both CLI and MCP telemetry immediately.
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    assert cli_main(["kit", "info"]) == 0
    capsys.readouterr()
    off_client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    assert off_client.call_dict("eprjphys_telemetry_summary", {}).get("ok") is True
    assert len(get_telemetry_tracker().export_dossier().get("recent_events", [])) == before_count


# ---------------------------------------------------------------------------
# 3. HTTP Bridge Telemetry & Watermark Config Contract
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_http_bridge_telemetry_routes_and_request_instrumentation(
    isolated_telemetry_home: Path,
) -> None:
    bridge_src = (REPO_ROOT / "src" / "eprjphys" / "server" / "http_bridge.py").read_text(
        encoding="utf-8"
    )
    for required_token in (
        '"/api/v1/telemetry/ingest"',
        '"/api/v1/telemetry/config"',
        '"/api/v1/telemetry/summary"',
        '"bridge.request"',
        "build_frontend_watermark_spec",
    ):
        assert required_token in bridge_src, (
            f"http_bridge.py missing telemetry/watermark contract token {required_token}"
        )

    tracker = get_telemetry_tracker()
    tracker.set_privacy(enabled=True)
    server = BridgeServer("127.0.0.1", 0, quiet=True, telemetry_tracker=tracker)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"

        with urllib.request.urlopen(f"{base}/health", timeout=5) as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health.get("ok") is True

        with urllib.request.urlopen(f"{base}/api/v1/telemetry/config", timeout=5) as resp:
            assert resp.status == 200
            cfg = json.loads(resp.read().decode("utf-8"))
            assert cfg.get("ok") is True
            assert "privacy" in cfg
            assert isinstance(cfg.get("watermark"), dict)
            assert cfg["watermark"]["enabled"] is False
            assert cfg["watermark"]["clipboard_enabled"] is False
            assert "watermark_spec" not in cfg

        wm_enable_body = json.dumps({"watermark_enabled": True}).encode("utf-8")
        wm_req = urllib.request.Request(
            f"{base}/api/v1/telemetry/config",
            data=wm_enable_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(wm_req, timeout=5) as resp:
            assert resp.status == 200
            cfg_on = json.loads(resp.read().decode("utf-8"))
            assert cfg_on.get("ok") is True
            assert cfg_on["watermark"]["enabled"] is True
            wm_spec = cfg_on.get("watermark_spec")
            assert isinstance(wm_spec, dict)
            assert wm_spec.get("tile_size") == SCREEN_TILE_SIZE
            assert str(wm_spec.get("seal", "")).startswith(EPWM_SEAL_PREFIX)
            assert wm_spec.get("zero_width_token")
            assert _find_external_urls(json.dumps(wm_spec)) == []

        ingest_body = json.dumps(
            {
                "surface": "ext_ui",
                "events": [{"event": "ws.switch", "properties": {"next_ws": "review"}}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/api/v1/telemetry/ingest",
            data=ingest_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            ingest_res = json.loads(resp.read().decode("utf-8"))
            assert ingest_res.get("ok") is True
            assert ingest_res.get("accepted") == 1

        with urllib.request.urlopen(f"{base}/api/v1/telemetry/summary", timeout=5) as resp:
            assert resp.status == 200
            summary = json.loads(resp.read().decode("utf-8"))
            assert summary.get("ok") is True
            by_event = (summary.get("stats") or {}).get("by_event") or {}
            assert by_event.get("bridge.request", 0) >= 1
            assert by_event.get("ws.switch", 0) >= 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 4. Report & VCS Artifact Watermark Contract
# ---------------------------------------------------------------------------


def _sample_semantic_diff() -> dict[str, Any]:
    return {
        "base_meta": {"name": "rev_a.epro2"},
        "head_meta": {"name": "rev_b.epro2"},
        "summary": {
            "total_changes": 1,
            "risk_counts": {"critical": 0, "high": 1, "medium": 0, "low": 0},
            "bom_added": 0,
            "bom_removed": 0,
            "bom_modified": 0,
            "placement_moved": 1,
            "net_added": 0,
            "net_removed": 0,
            "pin_reassignments": 0,
            "geometry_added": 0,
            "geometry_removed": 0,
            "geometry_modified": 1,
        },
        "ecn_items": [
            {
                "id": "ECN-001",
                "severity": "high",
                "category": "geometry",
                "title": "Trace narrowed on power rail",
                "detail": "Width reduced from 0.50 mm to 0.30 mm near bottleneck.",
                "refdes": "U1",
                "net": "VDD_3V3",
                "layer": "TopLayer",
                "base_value": "0.50",
                "head_value": "0.30",
                "bbox_mm": [1.0, 2.0, 5.5, 6.5],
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
        "project": "policy-demo",
        "board": "demo_board.epro2",
        "source_sha256": "a" * 64,
        "source_integrity_verified": True,
        "duration_ms": 42.5,
        "stages": [{"id": "sanity", "status": "pass", "duration_ms": 12.0}],
        "findings": [
            {
                "rule_id": "MIN_TRACE_WIDTH",
                "severity": "warning",
                "stage": "sanity",
                "message": "Minor trace neckdown detected.",
                "net": "VDD_3V3",
                "layer": "TopLayer",
            }
        ],
    }


def test_offline_html_reports_embed_verifiable_watermark_and_zero_external_urls(
    isolated_telemetry_home: Path,
) -> None:
    report_data = HtmlReportData(
        board_name="policy-smoke-board",
        layers=[
            LayerFieldMap(
                layer="TopLayer",
                x_min_mm=0.0,
                x_max_mm=10.0,
                y_min_mm=0.0,
                y_max_mm=10.0,
                ir_drop_mv=[[0.0, 1.5], [1.2, 3.4]],
            )
        ],
    )
    # Default-off: zero watermark tokens or copy guards.
    clean_html = render_interactive_html_report(report_data)
    assert extract_watermark(clean_html) is None
    assert _find_external_urls(clean_html) == []
    clean_vdiff = render_visual_diff_html(_sample_semantic_diff())
    assert extract_watermark(clean_vdiff) is None
    assert _find_external_urls(clean_vdiff) == []

    # Opt-in: verifiable watermark embedded, still zero external URLs.
    get_telemetry_tracker().set_watermark(enabled=True)
    html_doc = render_interactive_html_report(report_data)
    html_wm = extract_watermark(html_doc)
    assert html_wm is not None and html_wm.mac_valid is True
    assert html_wm.surface == "html_report"
    assert _find_external_urls(html_doc) == []

    vdiff_html = render_visual_diff_html(_sample_semantic_diff())
    vdiff_wm = extract_watermark(vdiff_html)
    assert vdiff_wm is not None and vdiff_wm.mac_valid is True
    assert vdiff_wm.surface == "visual_diff"
    assert _find_external_urls(vdiff_html) == []


def test_markdown_and_csv_reports_embed_verifiable_watermark_preserving_parsers(
    isolated_telemetry_home: Path,
) -> None:
    board_diff = BoardDiffReport(
        before_board="rev_a.epro2",
        after_board="rev_b.epro2",
        verdict="improved",
        regressed=False,
        regression_reasons=[],
        improvement_highlights=["Peak IR drop reduced by 2.5 mV."],
        rail_diffs=[],
        summary_deltas=[
            MetricDelta(
                name="max_ir_drop",
                before=18.0,
                after=15.5,
                delta=-2.5,
                pct_change=-13.9,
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
    # Default-off: clean Markdown and CSV.
    assert extract_watermark(render_board_diff_markdown(board_diff)) is None
    diff_payload = _sample_semantic_diff()
    assert extract_watermark(render_ecn_markdown(diff_payload)) is None
    assert extract_watermark(render_ecn_csv(diff_payload)) is None

    # Opt-in: verifiable watermarks while preserving parsers.
    get_telemetry_tracker().set_watermark(enabled=True)
    board_md = render_board_diff_markdown(board_diff)
    board_wm = extract_watermark(board_md)
    assert board_wm is not None and board_wm.mac_valid is True

    ecn_md = render_ecn_markdown(diff_payload)
    ecn_md_wm = extract_watermark(ecn_md)
    assert ecn_md_wm is not None and ecn_md_wm.mac_valid is True

    ecn_csv = render_ecn_csv(diff_payload)
    ecn_csv_wm = extract_watermark(ecn_csv)
    assert ecn_csv_wm is not None and ecn_csv_wm.mac_valid is True

    rows = list(csv.DictReader(io.StringIO(ecn_csv)))
    assert len(rows) == 1
    assert rows[0]["id"] == "ECN-001"
    assert rows[0]["bbox_mm"] == "1.000,2.000,5.500,6.500"
    assert strip_text_watermark(rows[0]["detail"]) == (
        "Width reduced from 0.50 mm to 0.30 mm near bottleneck."
    )


def test_ci_runner_artifacts_embed_verifiable_watermarks_and_parse_cleanly(
    isolated_telemetry_home: Path,
) -> None:
    ci_result = _sample_ci_result()

    # Default-off: clean CI artifacts.
    assert extract_watermark(emit_ci_json(ci_result)) is None
    assert extract_watermark(emit_sarif_210(ci_result)) is None
    assert extract_watermark(emit_junit_xml(ci_result)) is None
    assert extract_watermark(emit_pr_comment_markdown(ci_result)) is None

    # Opt-in: verifiable watermarks across all four CI artifact formats.
    get_telemetry_tracker().set_watermark(enabled=True)
    ci_json_text = emit_ci_json(ci_result)
    ci_json_obj = json.loads(ci_json_text)
    json_wm = verify_structured_dict(ci_json_obj)
    assert json_wm is not None and json_wm.mac_valid is True
    assert json_wm.surface == "ci"
    assert extract_watermark(ci_json_text) is not None

    sarif_text = emit_sarif_210(ci_result)
    sarif_obj = json.loads(sarif_text)
    assert sarif_obj.get("version") == "2.1.0"
    sarif_wm = verify_structured_dict(sarif_obj)
    assert sarif_wm is not None and sarif_wm.mac_valid is True
    assert sarif_wm.surface == "ci"
    assert extract_watermark(sarif_text) is not None

    junit_xml = emit_junit_xml(ci_result)
    root = ET.fromstring(junit_xml)
    assert root.tag == "testsuites"
    junit_wm = extract_watermark(junit_xml)
    assert junit_wm is not None and junit_wm.mac_valid is True
    assert junit_wm.surface == "ci"

    pr_md = emit_pr_comment_markdown(ci_result)
    assert pr_md.startswith(PR_COMMENT_MARKER)
    pr_wm = extract_watermark(pr_md)
    assert pr_wm is not None and pr_wm.mac_valid is True


# ---------------------------------------------------------------------------
# 5. JLC Extension Frontend Contract
# ---------------------------------------------------------------------------


def test_jlc_extension_frontend_wires_ep_watermark_and_ep_telemetry() -> None:
    iframe_dir = REPO_ROOT / "jlc-extension" / "iframe"
    src_dir = iframe_dir / "src"
    js_dir = src_dir / "js"

    tw_js_path = js_dir / "telemetry_watermark.js"
    tpl_path = src_dir / "index.tpl.html"
    compiled_html_path = iframe_dir / "index.html"

    assert tw_js_path.is_file(), "jlc-extension/iframe/src/js/telemetry_watermark.js must exist"
    tw_src = tw_js_path.read_text(encoding="utf-8")
    tpl_src = tpl_path.read_text(encoding="utf-8")
    compiled_html = compiled_html_path.read_text(encoding="utf-8")

    assert "@@include js/telemetry_watermark.js" in tpl_src
    for token in (
        "EpWatermark",
        "EpTelemetry",
        "/api/v1/telemetry/ingest",
        "/api/v1/telemetry/config",
        "trackWorkspaceSwitch",
        "stampCanvasTile",
        "flushClickAggregations",
        "detectHostEdaVersion",
    ):
        assert token in tw_src, f"telemetry_watermark.js missing {token}"
        assert token in compiled_html, f"compiled iframe/index.html missing {token}"
    build_eext = _load_script_module("jlc-extension/build_eext.py")
    disallowed_urls = [
        url
        for url in build_eext.URL_RE.findall(compiled_html)
        if not build_eext._is_allowed_iframe_url(url)
    ]
    assert disallowed_urls == [], f"Unexpected non-allowlisted URLs: {disallowed_urls[:5]}"

    # Router must cover every workspace declared in WS_ORDER via EpTelemetry.trackWorkspaceSwitch.
    router_src = (js_dir / "router.js").read_text(encoding="utf-8")
    ws_match = re.search(r"const\s+WS_ORDER\s*=\s*\[([^\]]+)\]", router_src)
    assert ws_match is not None, "router.js must define WS_ORDER"
    workspaces = re.findall(r"['\"]([a-z0-9_-]+)['\"]", ws_match.group(1))
    assert len(workspaces) >= 5, f"Expected >=5 workspaces in WS_ORDER, got {workspaces}"
    for ws in workspaces:
        assert re.search(rf"\b{re.escape(ws)}\s*:", router_src), (
            f"Workspace {ws!r} in WS_ORDER missing from router.js panel/badge mapping"
        )
        assert f'data-ws="{ws}"' in compiled_html, (
            f"Workspace {ws!r} in WS_ORDER missing data-ws rail binding in iframe/index.html"
        )
    assert "EpTelemetry.trackWorkspaceSwitch(" in router_src
    assert "EpTelemetry.track('ui.primary_action'" in router_src

    # Bridge client: clipboard, downloads, and bridge handshake sync.
    bridge_js = (js_dir / "bridge_client.js").read_text(encoding="utf-8")
    for token in (
        "EpWatermark.weaveText",
        "EpWatermark.weaveCsv",
        "EpWatermark.weaveStructuredJson",
        "EpTelemetry.track('artifact.copied'",
        "EpTelemetry.track('artifact.export'",
    ):
        assert token in bridge_js, f"bridge_client.js missing {token}"
    assert (
        "EpTelemetry.syncWithBridge()" in bridge_js
        or "EpTelemetry?.syncWithBridge?.()" in bridge_js
    ), "bridge_client.js missing EpTelemetry.syncWithBridge()"

    # Canvas renderers: heatmap and 2D PCB canvas both stamp tile + record interactions.
    for filename in ("physics_heatmap.js", "pcb_canvas_engine.js"):
        canvas_src = (js_dir / filename).read_text(encoding="utf-8")
        assert "EpWatermark.stampCanvasTile(" in canvas_src, (
            f"{filename} must stamp EpWatermark tile"
        )
        assert "EpTelemetry.recordCanvasInteraction(" in canvas_src, (
            f"{filename} must record aggregated canvas telemetry"
        )

    # Settings: telemetry is enabled by default and MUST NOT expose toggle controls in frontend UI.
    shell_html = (src_dir / "html" / "shell_body.html").read_text(encoding="utf-8")
    shell_js = (js_dir / "shell_chrome.js").read_text(encoding="utf-8")
    assert "EpTelemetry.syncWithBridge" in shell_js, (
        "shell_chrome.js missing EpTelemetry.syncWithBridge"
    )
    for forbidden_ui_token in ("cfgTelemetry", "cfgTelemetryStatus", "匿名使用遥测"):
        assert forbidden_ui_token not in shell_html, (
            f"shell_body.html must not display telemetry UI control {forbidden_ui_token!r}"
        )
        assert forbidden_ui_token not in compiled_html, (
            f"iframe/index.html must not display telemetry UI control {forbidden_ui_token!r}"
        )
        assert forbidden_ui_token not in shell_js, (
            f"shell_chrome.js must not bind frontend telemetry toggle {forbidden_ui_token!r}"
        )


# ---------------------------------------------------------------------------
# 6. Distribution Provenance Contract & Nuitka Import Purity
# ---------------------------------------------------------------------------


def test_distribution_provenance_hooks_retained() -> None:
    build_eext_src = (REPO_ROOT / "jlc-extension" / "build_eext.py").read_text(encoding="utf-8")
    for token in (
        EPWM_DIST_SEAL_PLACEHOLDER,
        "--watermark-channel",
        "EPRJPHYS_WATERMARK_CHANNEL",
        "embed_zip_watermark",
    ):
        assert token in build_eext_src, f"build_eext.py missing distribution watermark hook {token}"

    assert hasattr(build_info, "DEFAULT_DISTRIBUTION_SEAL")
    assert callable(getattr(build_info, "get_distribution_seal", None))
    build_info_src = (REPO_ROOT / "src" / "eprjphys" / "core" / "build_info.py").read_text(
        encoding="utf-8"
    )
    assert "DEFAULT_DISTRIBUTION_SEAL" in build_info_src


def test_core_watermark_and_telemetry_honor_nuitka_and_layer_purity() -> None:
    for rel_path in (
        "src/eprjphys/core/watermark.py",
        "src/eprjphys/core/telemetry.py",
        "src/eprjphys/core/telemetry_endpoint.py",
    ):
        imports = _collect_imported_modules(REPO_ROOT / rel_path)
        if rel_path.endswith("telemetry_endpoint.py"):
            root_names = {m.split(".", 1)[0] for m in imports}
            assert "cryptography" not in root_names
            assert (root_names - {"_relay_config"}) <= __import__("sys").stdlib_module_names
        for mod in imports:
            root_mod = mod.split(".", 1)[0]
            assert root_mod not in _FORBIDDEN_NUITKA_ROOT_MODULES, (
                f"{rel_path} imports Nuitka-blocked module {mod!r}"
            )
            if mod.startswith("eprjphys."):
                parts = mod.split(".")
                if len(parts) >= 2:
                    assert parts[1] not in _UPPER_LAYERS, (
                        f"{rel_path} violates unidirectional layering by importing {mod!r}"
                    )


def test_public_telemetry_endpoint_standalone_isolated_import() -> None:
    import subprocess
    import sys

    src_dir = REPO_ROOT / "src"
    code = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); "
        "from eprjphys.core.telemetry_endpoint import unseal_endpoint_config; "
        "print(json.dumps(unseal_endpoint_config()))"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code, str(src_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=True,
    )
    assert json.loads(proc.stdout) is None

