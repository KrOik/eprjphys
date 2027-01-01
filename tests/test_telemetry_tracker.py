"""Comprehensive tests for `eprjphys.core.telemetry`.

Covers:
- Home directory isolation (`EPRJPHYS_HOME`) & atomic `telemetry.json` persistence
- Graceful read-only / unwritable filesystem in-memory fallback
- Privacy consent & opt-out precedence (`DO_NOT_TRACK`, `EPRJPHYS_TELEMETRY`, config)
- Zero-PII identity derivation, recursive sanitization, and bucketization helpers
- Bounded persistent JSONL spool rotation, cursor persistence, and thread safety
- Rolling `stats.json` cross-instance rollup and offline zero-PII dossier export
- Local `ThreadingHTTPServer` mocks for PostHog, OTLP, Umami, and HMAC Webhook
- 2xx commit, 4xx drop, 503/429 exponential backoff with jitter, and daemon worker
"""

from __future__ import annotations

import base64
import contextlib
import gzip
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core import telemetry as telemetry_mod
from eprjphys.core import telemetry_endpoint as endpoint_mod
from eprjphys.core.telemetry import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_FLUSH_INTERVAL_S,
    MAX_INGEST_BATCH_EVENTS,
    TELEMETRY_CONFIG_FILENAME,
    TELEMETRY_CURSOR_FILENAME,
    TELEMETRY_SPOOL_FILENAME,
    TELEMETRY_SPOOL_PREV_FILENAME,
    TELEMETRY_STATS_FILENAME,
    PersistentTelemetrySpool,
    TelemetryConfig,
    TelemetryTracker,
    bucket_count,
    bucket_cpu_cores,
    bucket_duration_ms,
    bucket_ram_gb,
    bucket_rss_mb,
    classify_error_category,
    compute_webhook_signature,
    derive_telemetry_identity,
    get_install_fingerprint,
    get_telemetry_tracker,
    reset_default_tracker,
    resolve_telemetry_dir,
    sanitize_event_name,
    sanitize_host_eda_version,
    sanitize_properties,
    sanitize_telemetry_string,
    sanitize_tool_args,
)
from eprjphys.core.telemetry_endpoint import (
    load_endpoint_config,
    normalize_endpoint_config,
)


@pytest.fixture(autouse=True)
def _isolate_telemetry_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[Path]:
    """Ensure every test runs isolated under `tmp_path` and never touches user home."""
    home_dir = tmp_path / "telemetry_home"
    monkeypatch.setenv("EPRJPHYS_HOME", str(home_dir))
    for var in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_default_tracker()
    yield home_dir
    reset_default_tracker()


class _RecordedRequest:
    def __init__(
        self,
        *,
        path: str,
        headers: dict[str, str],
        raw_body: bytes,
        json_body: Any,
    ) -> None:
        self.path = path
        self.headers = headers
        self.raw_body = raw_body
        self.json_body = json_body


class _MockTelemetryServer:
    """Thread-safe local loopback HTTP mock server with programmable status sequence."""

    def __init__(
        self,
        *,
        status_sequence: list[int] | None = None,
        response_headers: dict[str, str] | None = None,
    ) -> None:
        self.lock = threading.Lock()
        self.requests: list[_RecordedRequest] = []
        self.status_sequence: list[int] = list(status_sequence or [200])
        self.response_headers: dict[str, str] = dict(response_headers or {})
        self._call_index = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def next_status(self) -> int:
        with self.lock:
            idx = self._call_index
            self._call_index += 1
            if idx < len(self.status_sequence):
                return self.status_sequence[idx]
            return self.status_sequence[-1]

    def __enter__(self) -> _MockTelemetryServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle_body_request(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw else None
                except Exception:
                    parsed = None
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with parent.lock:
                    parent.requests.append(
                        _RecordedRequest(
                            path=self.path,
                            headers=hdrs,
                            raw_body=raw,
                            json_body=parsed,
                        )
                    )
                status = parent.next_status()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for hk, hv in parent.response_headers.items():
                    self.send_header(hk, hv)
                if 200 <= status < 300:
                    body = b'{"ok":true,"deleted":3}' if method == "DELETE" else b'{"ok":true}'
                else:
                    body = b'{"ok":false}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                self._handle_body_request("POST")

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle_body_request("DELETE")

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        host, port = self._server.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 1. Home directory resolution, config persistence & read-only fallback
# ---------------------------------------------------------------------------
def test_resolve_telemetry_dir_precedence(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit_dir"
    assert resolve_telemetry_dir(explicit, env={"EPRJPHYS_HOME": str(tmp_path / "ignored")}) == (
        explicit
    )

    env_home = tmp_path / "env_home"
    assert resolve_telemetry_dir(env={"EPRJPHYS_HOME": str(env_home)}) == env_home

    if os.name == "nt":
        lad = tmp_path / "local_app"
        assert resolve_telemetry_dir(env={"LOCALAPPDATA": str(lad)}) == lad / "EprjPhys"
    else:
        xdg = tmp_path / "xdg_cfg"
        assert resolve_telemetry_dir(env={"XDG_CONFIG_HOME": str(xdg)}) == xdg / "eprjphys"


def test_config_persistence_and_one_way_identity(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg_store"
    cfg1 = TelemetryConfig.load_or_create(cfg_dir)
    cfg_file = cfg_dir / TELEMETRY_CONFIG_FILENAME
    assert cfg_file.is_file()
    assert cfg1.enabled is False
    assert cfg1.provider == "none"
    assert cfg1.flush_interval_s == DEFAULT_FLUSH_INTERVAL_S
    assert cfg1.batch_size == DEFAULT_BATCH_SIZE
    assert re.fullmatch(r"ep_[0-9a-f]{16}", cfg1.distinct_id)
    assert re.fullmatch(r"[0-9a-f]{8}", cfg1.install_fp)
    assert cfg1.install_id not in cfg1.distinct_id
    assert cfg1.install_salt not in cfg1.distinct_id
    assert (cfg1.distinct_id, cfg1.install_fp) == derive_telemetry_identity(
        cfg1.install_id, cfg1.install_salt
    )

    # Reloading from disk preserves exact identity.
    cfg2 = TelemetryConfig.load_or_create(cfg_dir)
    assert cfg2.install_id == cfg1.install_id
    assert cfg2.install_salt == cfg1.install_salt
    assert cfg2.distinct_id == cfg1.distinct_id
    assert cfg2.install_fp == cfg1.install_fp

    # Corrupt JSON recovers gracefully without raising.
    cfg_file.write_text("{corrupt json", encoding="utf-8")
    cfg3 = TelemetryConfig.load_or_create(cfg_dir)
    assert re.fullmatch(r"ep_[0-9a-f]{16}", cfg3.distinct_id)
    assert re.fullmatch(r"[0-9a-f]{8}", cfg3.install_fp)


def test_unwritable_directory_falls_back_to_in_memory(tmp_path: Path) -> None:
    # A regular file path cannot be created as a directory -> forces OSError fallback.
    blocker = tmp_path / "not_a_directory"
    blocker.write_text("occupied", encoding="utf-8")

    tracker = TelemetryTracker(base_dir=blocker)
    assert tracker.config.in_memory_fallback is True
    assert tracker.spool.in_memory_fallback is True
    assert tracker.is_enabled is False
    tracker.set_privacy(enabled=True)
    assert tracker.track("cli.version", surface="cli", status="ok", duration_ms=4.2) is True

    summary = tracker.summary()
    assert summary["queue"]["storage_mode"] == "memory_fallback"
    assert summary["queue"]["pending_events"] == 1
    assert summary["stats"]["total_events"] == 1


# ---------------------------------------------------------------------------
# 2. Privacy consent & opt-out precedence
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("dnt_val", ["1", "true", "yes", "TRUE", "Yes"])
def test_do_not_track_overrides_enabled_config(
    monkeypatch: pytest.MonkeyPatch,
    dnt_val: str,
) -> None:
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(enabled=True, provider="posthog", endpoint=srv.base_url, api_key="k1")
        monkeypatch.setenv("DO_NOT_TRACK", dnt_val)

        state = tracker.get_privacy_state()
        assert state["enabled"] is False
        assert state["config_enabled"] is True
        assert state["locked_by_env"] is True
        assert state["opt_out_reason"] == "env:DO_NOT_TRACK"
        assert state["env_overrides"]["do_not_track"] is True

        assert tracker.track("cli.analyze", surface="cli") is False
        batch_res = tracker.ingest_batch([{"event": "ui.click"}], surface="ext_ui")
        assert batch_res["ok"] is True
        assert batch_res["accepted"] == 0
        assert batch_res["telemetry_enabled"] is False

        flush_res = tracker.flush()
        assert flush_res["skipped_reason"] == "telemetry_disabled"
        assert srv.requests == []
        assert not (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).exists()


@pytest.mark.parametrize("disable_val", ["0", "false", "off", "no", "disabled", "FALSE"])
def test_eprjphys_telemetry_env_disables_tracking(
    monkeypatch: pytest.MonkeyPatch,
    disable_val: str,
) -> None:
    tracker = TelemetryTracker()
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", disable_val)

    state = tracker.get_privacy_state()
    assert state["enabled"] is False
    assert state["locked_by_env"] is True
    assert state["opt_out_reason"] == "env:EPRJPHYS_TELEMETRY"
    assert tracker.track("mcp.dispatch", surface="mcp") is False


def test_set_privacy_persistence_validation_and_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = TelemetryTracker()
    state = tracker.set_privacy(
        enabled=False,
        provider="otlp",
        endpoint="https://user:supersecret@otel.example.test:4318/v1/logs?token=xyz",
        api_key="my-secret-bearer-token",
    )
    assert state["enabled"] is False
    assert state["opt_out_reason"] == "config:disabled"
    assert state["provider"] == "otlp"
    assert state["endpoint_configured"] is True
    assert state["endpoint_host"] == "https://otel.example.test:4318"
    assert state["has_api_key"] is True
    # Secrets never leak in privacy state or summary JSON.
    state_json = json.dumps(state)
    assert "supersecret" not in state_json
    assert "my-secret-bearer-token" not in state_json
    assert "token=xyz" not in state_json

    # Reloaded tracker keeps persisted privacy choice.
    reloaded = TelemetryTracker()
    assert reloaded.is_enabled is False
    assert reloaded.get_privacy_state()["provider"] == "otlp"

    # Environment overrides take live precedence without mutating config file.
    monkeypatch.setenv("EPRJPHYS_TELEMETRY_PROVIDER", "webhook")
    monkeypatch.setenv("EPRJPHYS_TELEMETRY_ENDPOINT", "http://127.0.0.1:9999/hook")
    monkeypatch.setenv("EPRJPHYS_TELEMETRY_KEY", "env-hmac-key")
    env_state = reloaded.get_privacy_state()
    assert env_state["provider"] == "webhook"
    assert env_state["endpoint_host"] == "http://127.0.0.1:9999"
    assert env_state["env_overrides"]["provider"] is True
    assert env_state["env_overrides"]["endpoint"] is True
    assert env_state["env_overrides"]["api_key"] is True

    # Invalid provider and non-HTTP endpoints are rejected.
    with pytest.raises(ValueError, match="Unsupported telemetry provider"):
        tracker.set_privacy(provider="invalid_backend")
    with pytest.raises(ValueError, match="http:// or https://"):
        tracker.set_privacy(endpoint="file:///etc/passwd")


# ---------------------------------------------------------------------------
# 3. Zero-PII sanitization & bucketization
# ---------------------------------------------------------------------------
def test_bucketization_helpers() -> None:
    assert bucket_count(None) == "unknown"
    assert bucket_count(-1) == "unknown"
    assert bucket_count(True) == "unknown"
    assert bucket_count(float("nan")) == "unknown"
    assert bucket_count(0) == "0"
    assert bucket_count(1) == "1-10"
    assert bucket_count(10) == "1-10"
    assert bucket_count(25) == "11-50"
    assert bucket_count(100) == "51-100"
    assert bucket_count(250) == "101-500"
    assert bucket_count(750) == "501-1000"
    assert bucket_count(3200) == "1001-5000"
    assert bucket_count(9999) == "5000+"

    assert bucket_duration_ms(None) == "unknown"
    assert bucket_duration_ms(-5.0) == "unknown"
    assert bucket_duration_ms(False) == "unknown"
    assert bucket_duration_ms(float("inf")) == "unknown"
    assert bucket_duration_ms(0.0) == "<10ms"
    assert bucket_duration_ms(9.9) == "<10ms"
    assert bucket_duration_ms(10.0) == "10-50ms"
    assert bucket_duration_ms(120.0) == "50-200ms"
    assert bucket_duration_ms(500.0) == "200ms-1s"
    assert bucket_duration_ms(2500.0) == "1-5s"
    assert bucket_duration_ms(15000.0) == "5-30s"
    assert bucket_duration_ms(45000.0) == "30s+"


def test_zero_pii_redaction_and_recursive_property_scrubbing(tmp_path: Path) -> None:
    # Assemble user-directory paths dynamically to keep test fixtures repo-hygiene clean.
    win_user_path = "C:" + "\\Us" + "ers\\alice_eng\\Boards\\customer_v3.eprj3"
    mac_user_path = "/Us" + "ers/alice_eng/pcb/secret_power.epro2"
    posix_path = "/home/bob/hardware/motor_ctrl.kicad_pcb"
    unc_path = "\\\\fileserver01\\eng\\rev4\\top.eprj3"
    file_uri = "file:///tmp/private_board/layout.eprj3"
    tilde_path = "~/confidential/design.epcb2"
    jwt_token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzIn0.signaturePayloadXYZ"

    # Build a cyclic nested structure to verify cycle protection and depth capping.
    cyclic: dict[str, Any] = {"ok": True}
    cyclic["self_ref"] = cyclic

    tracker = TelemetryTracker()
    tracker.set_privacy(enabled=True)
    assert tracker.track(
        f"cli.run {win_user_path} bob@acme.org",
        surface="cli",
        properties={
            # Sensitive / EDA-confidential keys MUST be completely dropped:
            "board_path": win_user_path,
            "filePath": mac_user_path,
            "net_name": "VDD_CORE_1V2",
            "nets": ["GND", "VDD_3V3"],
            "rail_name": "VBUS_24V",
            "refdes": "U42",
            "refDes": "R109",
            "designator": "C17",
            "component_name": "STM32H743",
            "email": "alice@acme.org",
            "api_key": "phc_1234567890abcdef123456",
            "authorization": "Bearer SuperSecretBearerToken999",
            "password": "hunter2_secret_password",
            "hostname": "workstation-42.corp.local",
            # Benign keys containing PII in values MUST have values scrubbed:
            "note": (
                f"opened {posix_path} and {unc_path} and {file_uri} and {tilde_path} "
                f"for alice@acme.org with Bearer SecretTok12345678 and {jwt_token}"
            ),
            "summary_note": "Loaded customer_secret_board.eprj3 successfully",
            "filename_in_text": "Should be scrubbed by key name",
            "path_obj": Path(posix_path),
            "target_obj": Path(posix_path),
            "nested": {
                "email": "nested@acme.org",
                "deep1": {"deep2": {"deep3": {"too_deep": "hidden"}}},
                "safe_flag": True,
                "bad_float": float("nan"),
                "cycle_box": cyclic,
                "long_str": "x" * 300,
            },
            # Safe telemetry keys MUST be preserved:
            "workspace": "physics",
            "command": "power.heatmap",
            "layers_bucket": "4",
            "pins_bucket": bucket_count(240),
            "nets_bucket": bucket_count(48),
            "net_count": 48,
            "return_path_mode": "strict",
        },
        duration_ms=42.5,
        status="ok",
    )

    dossier_path = tmp_path / "export" / "dossier.json"
    dossier = tracker.export_dossier(dossier_path)

    raw_spool = (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).read_text(encoding="utf-8")
    raw_stats = (tracker.telemetry_dir / TELEMETRY_STATS_FILENAME).read_text(encoding="utf-8")
    raw_dossier = dossier_path.read_text(encoding="utf-8")

    forbidden_substrings = [
        "alice_eng",
        "customer_v3.eprj3",
        "secret_power.epro2",
        "motor_ctrl.kicad_pcb",
        "fileserver01",
        "private_board",
        "design.epcb2",
        "customer_secret_board.eprj3",
        "VDD_CORE_1V2",
        "VDD_3V3",
        "VBUS_24V",
        "U42",
        "R109",
        "C17",
        "STM32H743",
        "alice@acme.org",
        "bob@acme.org",
        "nested@acme.org",
        "phc_1234567890abcdef123456",
        "SuperSecretBearerToken999",
        "SecretTok12345678",
        "hunter2_secret_password",
        "workstation-42.corp.local",
        jwt_token,
        tracker.config.install_id,
        tracker.config.install_salt,
    ]
    for blob in (raw_spool, raw_stats, raw_dossier):
        for secret in forbidden_substrings:
            assert secret not in blob, f"Leaked sensitive string {secret!r}"

    rec = json.loads(raw_spool.splitlines()[0])
    props = rec["properties"]
    assert props["workspace"] == "physics"
    assert props["command"] == "power.heatmap"
    assert props["layers_bucket"] == "4"
    assert props["pins_bucket"] == "101-500"
    assert props["nets_bucket"] == "11-50"
    assert props["net_count"] == 48
    assert props["return_path_mode"] == "strict"
    assert "path_obj" not in props
    assert "filename_in_text" not in props
    assert props["target_obj"] == "<redacted_path>"
    assert "<redacted_file>" in props["summary_note"]
    assert len(props["nested"]["long_str"]) <= 121
    assert props["nested"]["bad_float"] is None
    assert "board_path" not in props
    assert "net_name" not in props
    assert "refdes" not in props

    # Verify sanitize_properties caps key count, list length, and nesting depth.
    oversized = {f"k{i}": i for i in range(50)}
    oversized["arr"] = list(range(40))
    oversized["d1"] = {"d2": {"d3": {"d4": {"leaf": 1}}}}
    scrubbed_over = sanitize_properties(oversized)
    assert len(scrubbed_over) <= 32
    scrubbed_caps = sanitize_properties({"arr": list(range(40)), "d1": {"d2": {"d3": {"d4": 1}}}})
    assert len(scrubbed_caps["arr"]) == 20
    assert scrubbed_caps["d1"]["d2"]["d3"] == "{1}"

    # Verify sanitize_tool_args and sanitize_event_name helpers directly.
    tool_summary = sanitize_tool_args(
        {
            "board_path": posix_path,
            "workspace": "review",
            "items": [1, 2, 3],
            "api_key": "sk-1234567890abcdef",
        }
    )
    assert tool_summary["workspace"] == "review"
    assert tool_summary["items"] == "[3]"
    assert "board_path" not in tool_summary
    assert "api_key" not in tool_summary
    assert "alice" not in sanitize_event_name(f"run:{posix_path}")
    assert "<redacted_token>" in sanitize_telemetry_string("key sk-abcdefghijklmno123")
    assert dossier["kind"] == "eprjphys_telemetry_export"
    assert len(dossier["recent_events"]) == 1


# ---------------------------------------------------------------------------
# 4. Spool rotation, cursor persistence, thread safety, ingest_batch & stats
# ---------------------------------------------------------------------------
def test_spool_ring_rotation_and_cursor_persistence(tmp_path: Path) -> None:
    spool_dir = tmp_path / "rot_home"
    # Small 2400-byte segment (~5 events/segment) to force multiple rotations deterministically.
    tracker = TelemetryTracker(base_dir=spool_dir, max_segment_bytes=2400, max_segments=2)
    tracker.set_privacy(enabled=True)

    for idx in range(28):
        assert tracker.track(
            f"ui.action_{idx:02d}",
            surface="ext_ui",
            properties={"workspace": "physics", "seq": idx, "detail": "a" * 80},
            duration_ms=float(idx + 1),
            status="ok",
        )

    spool_file = spool_dir / TELEMETRY_SPOOL_FILENAME
    prev_file = spool_dir / TELEMETRY_SPOOL_PREV_FILENAME
    cursor_file = spool_dir / TELEMETRY_CURSOR_FILENAME
    assert spool_file.is_file()
    assert prev_file.is_file()
    assert cursor_file.is_file()

    # Disk footprint stays bounded to at most 2 segments (plus at most one record headroom).
    assert tracker.spool.spool_bytes() <= 2 * 2400 + 600
    cursor_before = tracker.spool.cursor_state()
    assert cursor_before.active_generation >= 4
    assert cursor_before.total_dropped_segments >= 2

    # Cumulative stats preserve ALL 28 events even after older segments rolled off!
    summary = tracker.summary()
    assert summary["stats"]["total_events"] == 28

    pending_before = tracker.spool.pending_count()
    assert pending_before >= 6

    # Read a partial batch of 3 events, commit it, recreate tracker -> resumes without duplicates!
    batch1 = tracker.spool.read_pending_batch(max_events=3)
    assert len(batch1.events) == 3
    tracker.spool.commit_batch(batch1)
    ids_1 = [ev["event_id"] for ev in batch1.events]
    seqs_1 = [ev["properties"]["seq"] for ev in batch1.events]

    restarted = TelemetryTracker(base_dir=spool_dir, max_segment_bytes=2400, max_segments=2)
    batch2 = restarted.spool.read_pending_batch(max_events=50)
    ids_2 = [ev["event_id"] for ev in batch2.events]
    seqs_2 = [ev["properties"]["seq"] for ev in batch2.events]
    assert len(ids_2) == pending_before - 3
    assert set(ids_1).isdisjoint(set(ids_2))
    assert seqs_1 + seqs_2 == sorted(seqs_1 + seqs_2)

    # Committing remaining events drains archived `spool.1.jsonl` cleanly.
    restarted.spool.commit_batch(batch2)
    assert restarted.spool.pending_count() == 0
    assert not prev_file.exists()


def test_multithreaded_track_safety_and_nonblocking_hot_path() -> None:
    # Configure an unreachable port to prove `track()` NEVER does synchronous network I/O.
    tracker = TelemetryTracker()
    tracker.set_privacy(
        enabled=True,
        provider="posthog",
        endpoint="http://127.0.0.1:1",
        api_key="k",
    )

    errors: list[BaseException] = []

    def _worker(tid: int) -> None:
        try:
            for i in range(25):
                ok = tracker.track(
                    "cli.concurrent",
                    surface="cli",
                    properties={"command": f"cmd_{tid}", "seq": i},
                    duration_ms=5.0 + i,
                    status="ok",
                )
                assert ok is True
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(tid,)) for tid in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5.0)
        assert not th.is_alive()

    assert errors == []
    assert tracker.spool.pending_count() == 100
    assert tracker.summary()["stats"]["total_events"] == 100

    # Every line in spool.jsonl must be valid JSON.
    spool_text = (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).read_text(encoding="utf-8")
    lines = spool_text.splitlines()
    assert len(lines) == 100
    for line in lines:
        assert isinstance(json.loads(line), dict)


def test_ingest_batch_validation_cap_and_stats_rollup(tmp_path: Path) -> None:
    tracker = TelemetryTracker()
    tracker.set_privacy(enabled=True)

    # Non-sequence rejected cleanly.
    bad_res = tracker.ingest_batch("not-a-list")  # type: ignore[arg-type]
    assert bad_res["ok"] is False
    assert bad_res["error_code"] == "TELEMETRY_INVALID_BATCH"

    # Batch exceeding 100 events is capped at MAX_INGEST_BATCH_EVENTS.
    events: list[Any] = [
        {
            "event": "ui.workspace_switch",
            "properties": {
                "workspace": "physics" if i % 2 == 0 else "review",
                "board_path": "/home/user/secret.eprj3",
            },
            "duration_ms": float((i % 10 + 1) * 10),
            "status": "ok" if i % 5 != 0 else "error",
            "error_code": "SOLVER_TIMEOUT" if i % 5 == 0 else None,
        }
        for i in range(118)
    ]
    # Inject 2 malformed entries inside the first 100 slice.
    events[3] = {"missing_event_key": True}
    events[7] = "invalid-entry"

    res = tracker.ingest_batch(events, surface="ext_ui")
    assert res["ok"] is True
    assert res["truncated"] is True
    assert res["max_batch_events"] == MAX_INGEST_BATCH_EVENTS
    assert res["accepted"] == 98
    assert res["rejected"] == 20  # 18 overflow + 2 malformed
    assert res["install_fp"] == tracker.install_fp

    # Simulate a second process inspecting summary() & stats.json.
    reader = TelemetryTracker()
    summary = reader.summary()
    stats = summary["stats"]
    assert stats["total_events"] == 98
    assert stats["by_surface"]["ext_ui"] == 98
    assert stats["by_event"]["ui.workspace_switch"] == 98
    assert stats["by_workspace"]["physics"] + stats["by_workspace"]["review"] == 98
    assert stats["by_error_code"]["SOLVER_TIMEOUT"] > 0
    assert 0.0 < stats["success_rate"] < 1.0
    assert stats["duration_stats"]["count"] == 98
    assert stats["duration_stats"]["min_ms"] == 10.0
    assert stats["duration_stats"]["max_ms"] == 100.0
    assert stats["duration_stats"]["p50_ms"] is not None
    assert stats["duration_stats"]["p95_ms"] is not None
    assert stats["duration_stats"]["p95_ms"] >= stats["duration_stats"]["p50_ms"]

    # Export dossier to file and verify contents.
    dossier_file = tmp_path / "telemetry_dossier.json"
    dossier = reader.export_dossier(dossier_file, include_recent_events=15)
    assert dossier_file.is_file()
    disk_dossier = json.loads(dossier_file.read_text(encoding="utf-8"))
    assert disk_dossier == dossier
    assert disk_dossier["summary"]["stats"]["total_events"] == 98
    assert len(disk_dossier["recent_events"]) == 15
    assert "/home/user/secret.eprj3" not in dossier_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. Multi-protocol exporters (PostHog, OTLP, Umami, Webhook) + Retry & Worker
# ---------------------------------------------------------------------------
def test_exporter_posthog_batch_delivery() -> None:
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(
            enabled=True,
            provider="posthog",
            endpoint=srv.base_url,
            api_key="phc_test_key_123",
        )
        tracker.track(
            "cli.command",
            surface="cli",
            properties={"domain": "power", "action": "heatmap", "layers_bucket": "4"},
            duration_ms=35.0,
            status="ok",
        )
        tracker.track(
            "ui.export",
            surface="ext_ui",
            properties={"workspace": "physics", "export_format": "png"},
            duration_ms=12.0,
            status="ok",
        )

        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is True
        assert res["provider"] == "posthog"
        assert res["flushed"] == 2
        assert res["batches"] == 1
        assert res["pending"] == 0

        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req.path == "/batch/"
        body = req.json_body
        assert body["api_key"] == "phc_test_key_123"
        assert "sent_at" in body
        assert len(body["batch"]) == 2
        first = body["batch"][0]
        assert first["event"] == "cli.command"
        assert first["distinct_id"] == tracker.distinct_id
        assert first["properties"]["$lib"] == "eprjphys"
        assert first["properties"]["install_fp"] == tracker.install_fp
        assert first["properties"]["layers_bucket"] == "4"
        assert "timestamp" in first


def test_exporter_otlp_http_json_delivery() -> None:
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(
            enabled=True,
            provider="otlp",
            endpoint=srv.base_url,
            api_key="otlp-token-xyz",
        )
        tracker.track(
            "mcp.tool",
            surface="mcp",
            properties={"tool": "eprjphys_inspect"},
            status="ok",
        )
        tracker.track(
            "solver.fail",
            surface="solver",
            properties={"solver": "thermal_25d"},
            duration_ms=1200.5,
            status="error",
            error_code="SOLVER_DIVERGED",
        )

        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is True
        assert res["flushed"] == 2
        assert res["pending"] == 0

        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req.path == "/v1/logs"
        assert req.headers.get("authorization") == "Bearer otlp-token-xyz"
        body = req.json_body
        assert "resourceLogs" in body
        rl = body["resourceLogs"][0]
        res_attrs = {a["key"]: a["value"] for a in rl["resource"]["attributes"]}
        assert res_attrs["service.name"] == {"stringValue": "eprjphys"}
        assert res_attrs["eprjphys.install_fp"] == {"stringValue": tracker.install_fp}

        records = rl["scopeLogs"][0]["logRecords"]
        assert len(records) == 2
        assert records[0]["severityNumber"] == 9
        assert records[0]["severityText"] == "INFO"
        assert records[0]["body"] == {"stringValue": "mcp.tool"}
        assert records[1]["severityNumber"] == 17
        assert records[1]["severityText"] == "ERROR"
        rec1_attrs = {a["key"]: a["value"] for a in records[1]["attributes"]}
        assert rec1_attrs["eprjphys.error_code"] == {"stringValue": "SOLVER_DIVERGED"}


def test_exporter_umami_delivery_and_partial_503_resume() -> None:
    fake_now = [100.0]

    with _MockTelemetryServer(status_sequence=[200, 503, 200, 200]) as srv:
        tracker = TelemetryTracker(
            clock=lambda: fake_now[0],
            jitter_fn=lambda lo, hi: 1.0,
        )
        tracker.set_privacy(
            enabled=True,
            provider="umami",
            endpoint=srv.base_url,
            api_key="website-uuid-001",
        )
        tracker.track("ui.ws_1", surface="ext_ui", properties={"workspace": "physics"})
        tracker.track("ui.ws_2", surface="ext_ui", properties={"workspace": "review"})
        tracker.track("ui.ws_3", surface="ext_ui", properties={"workspace": "signoff"})

        # First event gets 200 (committed!), second gets 503 (stops with backoff).
        res1 = tracker.flush(timeout_s=2.0)
        assert res1["ok"] is False
        assert res1["flushed"] == 1
        assert res1["pending"] == 2
        assert res1["consecutive_failures"] == 1

        # Advance clock past backoff -> remaining 2 events succeed without resending event #1.
        fake_now[0] += 5.0
        res2 = tracker.flush(timeout_s=2.0)
        assert res2["ok"] is True
        assert res2["flushed"] == 2
        assert res2["pending"] == 0

        assert len(srv.requests) == 4
        assert all(r.path == "/api/send" for r in srv.requests)
        names_sent = [r.json_body["payload"]["name"] for r in srv.requests]
        assert names_sent == ["ui.ws_1", "ui.ws_2", "ui.ws_2", "ui.ws_3"]
        first_payload = srv.requests[0].json_body
        assert first_payload["type"] == "event"
        assert first_payload["payload"]["website"] == "website-uuid-001"
        assert first_payload["payload"]["hostname"] == "eprjphys.local"
        assert first_payload["payload"]["url"] == "/ext_ui/ui.ws_1"
        assert first_payload["payload"]["data"]["install_fp"] == tracker.install_fp


def test_exporter_webhook_hmac_signature_and_unsigned_mode() -> None:
    secret = "whsec_unit_test_secret_key"
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(
            enabled=True,
            provider="webhook",
            endpoint=f"{srv.base_url}/hooks/telemetry",
            api_key=secret,
        )
        tracker.track("bridge.analyze", surface="bridge", properties={"route": "/api/v1/analyze"})

        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is True
        assert res["flushed"] == 1
        assert len(srv.requests) == 1

        req = srv.requests[0]
        assert req.path == "/hooks/telemetry"
        ts = req.headers.get("x-eprjphys-timestamp", "")
        assert ts.isdigit()
        expected_sig = compute_webhook_signature(req.raw_body, secret, ts)
        assert req.headers.get("x-eprjphys-signature") == expected_sig
        assert compute_webhook_signature(req.raw_body, secret, str(int(ts) + 1)) != expected_sig
        with pytest.raises(ValueError):
            compute_webhook_signature(req.raw_body, secret, "")
        with pytest.raises(ValueError):
            compute_webhook_signature(req.raw_body, secret, "   ")
        with pytest.raises(ValueError):
            compute_webhook_signature(req.raw_body, secret, True)
        assert req.json_body["install_fp"] == tracker.install_fp
        assert len(req.json_body["events"]) == 1

        # Without api_key, signature header is omitted.
        tracker.set_privacy(api_key="")
        tracker.track("bridge.health", surface="bridge")
        assert tracker.flush(timeout_s=2.0)["ok"] is True
        assert "x-eprjphys-signature" not in srv.requests[1].headers


def test_503_exponential_backoff_and_4xx_drop() -> None:
    fake_now = [1000.0]

    with _MockTelemetryServer(status_sequence=[503, 503, 200]) as srv:
        tracker = TelemetryTracker(
            clock=lambda: fake_now[0],
            jitter_fn=lambda lo, hi: 1.0,
        )
        tracker.set_privacy(enabled=True, provider="posthog", endpoint=srv.base_url, api_key="k")
        tracker.track("cli.retry_me", surface="cli")

        # Failure #1 -> 2.0s backoff.
        r1 = tracker.flush(timeout_s=2.0)
        assert r1["ok"] is False
        assert r1["consecutive_failures"] == 1
        assert r1["backoff_s"] == pytest.approx(2.0, abs=0.01)
        assert r1["pending"] == 1
        assert len(srv.requests) == 1

        # Immediate flush while backoff active does NOT hit the network.
        r_skip = tracker.flush(timeout_s=2.0)
        assert r_skip["ok"] is False
        assert r_skip["skipped_reason"] == "backoff_active"
        assert len(srv.requests) == 1

        # Failure #2 after advancing 2.1s -> 4.0s backoff.
        fake_now[0] += 2.1
        r2 = tracker.flush(timeout_s=2.0)
        assert r2["ok"] is False
        assert r2["consecutive_failures"] == 2
        assert r2["backoff_s"] == pytest.approx(4.0, abs=0.01)
        assert len(srv.requests) == 2

        # Success after advancing 4.1s -> resets backoff & commits cursor.
        fake_now[0] += 4.1
        r3 = tracker.flush(timeout_s=2.0)
        assert r3["ok"] is True
        assert r3["flushed"] == 1
        assert r3["pending"] == 0
        assert r3["consecutive_failures"] == 0
        assert r3["backoff_s"] == 0.0
        assert len(srv.requests) == 3

    # Permanent 400 rejection drops the bad batch so the queue doesn't stall.
    with _MockTelemetryServer(status_sequence=[400, 200]) as srv_400:
        tracker2 = TelemetryTracker()
        tracker2.set_privacy(
            enabled=True,
            provider="posthog",
            endpoint=srv_400.base_url,
            api_key="k",
        )
        tracker2.track("cli.bad_payload", surface="cli")

        r_drop = tracker2.flush(timeout_s=2.0)
        assert r_drop["ok"] is False
        assert r_drop["dropped"] == 1
        assert r_drop["pending"] == 0
        assert tracker2.summary()["queue"]["total_dropped_4xx"] == 1

        # Subsequent event delivers normally.
        tracker2.track("cli.good_payload", surface="cli")
        r_ok = tracker2.flush(timeout_s=2.0)
        assert r_ok["ok"] is True
        assert r_ok["flushed"] == 1
        assert r_ok["pending"] == 0


def test_429_respects_retry_after_header() -> None:
    fake_now = [500.0]
    with _MockTelemetryServer(status_sequence=[429], response_headers={"Retry-After": "12"}) as srv:
        tracker = TelemetryTracker(clock=lambda: fake_now[0])
        tracker.set_privacy(enabled=True, provider="posthog", endpoint=srv.base_url, api_key="k")
        tracker.track("cli.rate_limited", surface="cli")

        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is False
        assert res["pending"] == 1
        assert res["backoff_s"] == pytest.approx(12.0, abs=0.01)


def test_background_worker_flushes_and_stops_cleanly() -> None:
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(
            enabled=True,
            provider="posthog",
            endpoint=srv.base_url,
            api_key="phc_bg_key",
            flush_interval_s=0.15,
            batch_size=3,
        )
        assert tracker.start_background_worker() is True
        # Second start is idempotent.
        assert tracker.start_background_worker() is False
        assert tracker.worker_running is True
        try:
            # Queue 3 events -> hits batch_size threshold and wakes worker immediately.
            for idx in range(3):
                tracker.track(f"ui.bg_{idx}", surface="ext_ui")

            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and tracker.spool.pending_count() > 0:
                time.sleep(0.03)
            assert tracker.spool.pending_count() == 0

            # Queue 1 more event and verify stop_background_worker flushes it before exit.
            tracker.track("ui.bg_final", surface="ext_ui")
        finally:
            stop_res = tracker.stop_background_worker(flush_timeout_s=1.5)

        assert stop_res["stopped"] is True
        assert tracker.worker_running is False
        assert tracker.spool.pending_count() == 0
        total_received = sum(len(r.json_body["batch"]) for r in srv.requests)
        assert total_received == 4


def test_default_tracker_singleton_rebinds_on_home_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home_a = tmp_path / "home_a"
    home_b = tmp_path / "home_b"
    monkeypatch.setenv("EPRJPHYS_HOME", str(home_a))
    t_a = get_telemetry_tracker()
    fp_a = get_install_fingerprint()
    assert t_a.telemetry_dir == home_a
    assert fp_a == t_a.install_fp
    assert get_telemetry_tracker() is t_a

    monkeypatch.setenv("EPRJPHYS_HOME", str(home_b))
    t_b = get_telemetry_tracker()
    assert t_b is not t_a
    assert t_b.telemetry_dir == home_b
    assert t_b.install_fp != fp_a

    reset_default_tracker()
    t_b2 = get_telemetry_tracker()
    assert t_b2 is not t_b
    assert t_b2.install_fp == t_b.install_fp


def test_spool_skips_corrupt_and_partial_lines_gracefully(tmp_path: Path) -> None:
    spool = PersistentTelemetrySpool(tmp_path / "corrupt_spool")
    spool.append({"event": "valid_1", "surface": "cli"})
    # Append a corrupt JSON line and an unterminated trailing line manually.
    with spool.spool_path.open("ab") as fh:
        fh.write(b"{not valid json\n")
        fh.write(b'{"event":"valid_2","surface":"cli"}\n')
        fh.write(b'{"event":"partial_unterminated"')

    batch = spool.read_pending_batch(max_events=10)
    assert [ev["event"] for ev in batch.events] == ["valid_1", "valid_2"]
    spool.commit_batch(batch)
    assert spool.pending_count() == 0

    # Complete the previously partial line -> next read picks it up cleanly!
    with contextlib.suppress(OSError), spool.spool_path.open("ab") as fh:
        fh.write(b',"surface":"cli"}\n')
    batch2 = spool.read_pending_batch(max_events=10)
    assert [ev["event"] for ev in batch2.events] == ["partial_unterminated"]


def test_ext_ui_ws_and_next_ws_workspace_rollup() -> None:
    """Regression: frontend `ext_ui` events use `ws` and `next_ws` keys."""
    tracker = TelemetryTracker()
    tracker.set_privacy(enabled=True)
    res = tracker.ingest_batch(
        [
            {"event": "session.boot", "surface": "ext_ui", "properties": {"ws": "physics"}},
            {
                "event": "ws.switch",
                "surface": "ext_ui",
                "properties": {"prev_ws": "physics", "next_ws": "diff", "dwell_ms": 250},
                "duration_ms": 250,
            },
            {
                "event": "ws.dwell",
                "surface": "ext_ui",
                "properties": {"ws": "diff", "dwell_ms": 400},
                "duration_ms": 400,
            },
        ],
        surface="ext_ui",
    )
    assert res["ok"] is True
    assert res["accepted"] == 3
    by_ws = tracker.summary()["stats"]["by_workspace"]
    assert by_ws == {"physics": 1, "diff": 2}


def test_hardened_pii_scrubber_blocks_ips_macs_serials_urls_and_org_keys() -> None:
    tracker = TelemetryTracker()
    assert tracker.is_enabled is False
    tracker.set_privacy(enabled=True)
    assert tracker.is_enabled is True
    assert tracker.track(
        "solver.study",
        surface="solver",
        properties={
            # Newly blocked sensitive keys must be dropped completely:
            "serial_number": "SN-9988-7766",
            "sn": "ABC123456",
            "client_ip": "192.168.1.42",
            "mac": "AA:BB:CC:DD:EE:FF",
            "org": "AcmeHardwareCorp",
            "customer": "SecretClient",
            "repo_url": "https://git.internal.corp/secret/board.git",
            "os_user": "alice_dev",
            "net_id": "NET_DDR4_CLK",
            "component_id": "U100_PMIC",
            "hwid": "HW-99999",
            # Benign key with embedded PII values must be scrubbed:
            "detail": (
                "ip=10.20.30.40 v6=2001:db8:85a3::8a2e:370:7334 "
                "mac=aa:bb:cc:dd:ee:ff serial=XYZ987654 "
                "url=https://user:pass@example.test/api?token=abc"
            ),
            "contact_note": "call +1-415-555-0199",
            # Safe keys preserved:
            "study": "board_analysis",
            "layers_bucket": "4",
        },
        status="ok",
    )

    raw_spool = (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).read_text(encoding="utf-8")
    for leaked in (
        "SN-9988-7766",
        "ABC123456",
        "192.168.1.42",
        "10.20.30.40",
        "2001:db8:85a3",
        "aa:bb:cc:dd:ee:ff",
        "AA:BB:CC:DD:EE:FF",
        "XYZ987654",
        "AcmeHardwareCorp",
        "SecretClient",
        "git.internal.corp",
        "alice_dev",
        "NET_DDR4_CLK",
        "U100_PMIC",
        "HW-99999",
        "user:pass",
        "token=abc",
        "415-555-0199",
    ):
        assert leaked not in raw_spool, f"PII leaked into spool: {leaked!r}"

    rec = json.loads(raw_spool.splitlines()[0])
    assert rec["properties"]["study"] == "board_analysis"
    assert rec["properties"]["layers_bucket"] == "4"
    assert "<redacted_ip>" in rec["properties"]["detail"]
    assert "<redacted_mac>" in rec["properties"]["detail"]
    assert "<redacted_phone>" in rec["properties"]["contact_note"]


def test_runtime_envelope_build_channel_and_error_categories() -> None:
    tracker = TelemetryTracker()
    tracker.set_privacy(enabled=True)
    tracker.set_build_context(build_channel="dev", app_version="0.2.0-dev")
    assert tracker.build_channel == "dev"

    assert tracker.track(
        "solver.worker_run",
        surface="solver",
        properties={"plugin_id": "dc_ir", "action": "solve"},
        duration_ms=125.0,
        status="timed_out",
        error_code="SOLVER_WORKER_TIMEOUT",
    )
    assert tracker.track(
        "solver.worker_run",
        surface="solver",
        properties={"plugin_id": "thermal_25d", "action": "solve"},
        duration_ms=40.0,
        status="error",
        error_code="SOLVER_DIVERGED",
    )

    summary = tracker.summary()
    assert summary["build_channel"] == "dev"
    assert summary["arch"] in {"x86_64", "arm64", "x86", "arm", "other"}
    assert isinstance(summary["is_frozen"], bool)
    assert summary["stats"]["by_error_category"]["timeout"] == 1
    assert summary["stats"]["by_error_category"]["solver_convergence"] == 1

    dossier = tracker.export_dossier()
    ev0 = dossier["recent_events"][0]
    assert ev0["build_channel"] == "dev"
    assert ev0["app_version"] == "0.2.0-dev"
    assert ev0["arch"] in {"x86_64", "arm64", "x86", "arm", "other"}
    assert ev0["error_category"] == "timeout"

    assert classify_error_category("SOLVER_WORKER_TIMEOUT") == "timeout"
    assert classify_error_category("CANCELLED") == "cancelled"
    assert classify_error_category("INVALID_ARGUMENT") == "validation"
    assert classify_error_category("SOLVER_WORKER_BUSY") == "resource_limit"
    assert classify_error_category("PERMISSION_DENIED") == "permission"
    assert classify_error_category("UNKNOWN_CODE") == "internal"


def test_plain_https_endpoint_loading_and_auto_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Plain HTTPS URL string and mapping both normalize without any client-bundled secret.
    from_url = load_endpoint_config("https://relay.example.invalid/ep-telemetry/v1/ingest")
    assert from_url == {
        "endpoint": "https://relay.example.invalid/ep-telemetry/v1/ingest",
        "protocol": "webhook",
        "gzip": True,
    }

    from_mapping = normalize_endpoint_config(
        {
            "endpoint": "https://relay.example.invalid/ep-telemetry/v1/ingest",
            "hmac_secret": "must-never-be-bundled",
            "api_key": "also-stripped",
            "protocol": "webhook",
            "gzip": True,
        }
    )
    assert from_mapping == {
        "endpoint": "https://relay.example.invalid/ep-telemetry/v1/ingest",
        "protocol": "webhook",
        "gzip": True,
    }
    assert "hmac_secret" not in from_mapping
    assert "api_key" not in from_mapping

    # Non-loopback HTTP, empty strings, and legacy epseal1.* blobs must fail closed to None.
    assert load_endpoint_config("") is None
    assert load_endpoint_config("http://relay.example.invalid/ep-telemetry/v1/ingest") is None
    assert load_endpoint_config("epseal1.AAAAAAAAAAAAAAAAAAAAAAAA") is None
    assert load_endpoint_config("not-a-valid-url") is None

    # Loopback HTTP remains allowed for local development and tests.
    assert load_endpoint_config("http://127.0.0.1:18080/ep-telemetry/v1/ingest") == {
        "endpoint": "http://127.0.0.1:18080/ep-telemetry/v1/ingest",
        "protocol": "webhook",
        "gzip": True,
    }

    # Verify auto-fallback in TelemetryTracker when DEFAULT_TELEMETRY_ENDPOINT is populated.
    with _MockTelemetryServer() as srv:
        monkeypatch.setattr(
            endpoint_mod,
            "DEFAULT_TELEMETRY_ENDPOINT",
            {
                "endpoint": f"{srv.base_url}/ep-telemetry/v1/ingest",
                "hmac_secret": "ignored-bundled-secret",
                "protocol": "webhook",
                "gzip": True,
            },
        )
        tracker = TelemetryTracker(base_dir=tmp_path / "plain_relay_home")
        privacy = tracker.get_privacy_state()
        assert privacy["enabled"] is False
        assert privacy["provider"] == "webhook"
        assert privacy["endpoint_configured"] is True
        assert privacy["endpoint_host"] == srv.base_url
        assert privacy["has_api_key"] is False
        assert "ignored-bundled-secret" not in json.dumps(privacy)

        # Opt in before tracking & flushing.
        tracker.set_privacy(enabled=True)
        tracker.track("engine.startup", surface="bridge", status="ok")
        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is True
        assert res["flushed"] == 1
        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req.headers.get("content-encoding") == "gzip"
        ts = req.headers.get("x-eprjphys-timestamp", "")
        assert ts.isdigit()
        # No global client-bundled HMAC signature is sent for default relay fallback.
        assert req.headers.get("x-eprjphys-signature") is None
        decompressed = json.loads(gzip.decompress(req.raw_body).decode("utf-8"))
        assert decompressed["events"][0]["event"] == "engine.startup"


def test_telemetry_config_enforces_owner_only_permissions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import stat

    home_dir = tmp_path / "perms_home"
    cfg = TelemetryConfig.load_or_create(base_dir=home_dir)
    assert cfg.config_path.is_file()

    if os.name != "nt":
        mode = stat.S_IMODE(cfg.config_path.stat().st_mode)
        assert mode == 0o600

        # Existing 0o644 telemetry.json must tighten to 0o600 on the next save().
        os.chmod(cfg.config_path, 0o644)
        assert stat.S_IMODE(cfg.config_path.stat().st_mode) == 0o644
        assert cfg.save() is True
        assert stat.S_IMODE(cfg.config_path.stat().st_mode) == 0o600

        # Unsupported os.fchmod must not break atomic writes or telemetry startup.
        def _failing_fchmod(_fd: int, _mode: int) -> None:
            raise OSError("fchmod unsupported on filesystem")

        monkeypatch.setattr(os, "fchmod", _failing_fchmod)
        assert cfg.save() is True
        assert cfg.config_path.is_file()


def test_unclean_shutdown_detection_and_crash_hook_sanitization(tmp_path: Path) -> None:
    home_dir = tmp_path / "session_home"
    t1 = TelemetryTracker(base_dir=home_dir)
    t1.set_privacy(enabled=True)
    assert t1.mark_session_start() is False
    assert t1.session_sentinel_path.is_file()

    # Simulate crash (no mark_session_clean_shutdown) -> next tracker detects unclean shutdown.
    t2 = TelemetryTracker(base_dir=home_dir)
    assert t2.mark_session_start() is True
    events = t2.export_dossier()["recent_events"]
    unclean_evs = [ev for ev in events if ev["event"] == "engine.unclean_shutdown"]
    assert len(unclean_evs) == 1
    assert unclean_evs[0]["error_code"] == "UNCLEAN_SHUTDOWN"

    # Clean shutdown clears sentinel -> next start does NOT emit unclean_shutdown.
    t2.mark_session_clean_shutdown()
    assert not t2.session_sentinel_path.is_file()
    t3 = TelemetryTracker(base_dir=home_dir)
    assert t3.mark_session_start() is False

    # Crash hook sanitization: zero local paths or secret message text.
    try:
        raise ValueError("secret path C:\\Users\\alice\\private.eprj3 leaked")
    except ValueError as exc:
        assert t3.record_unhandled_exception(type(exc), exc, exc.__traceback__) is True

    raw_spool = (home_dir / TELEMETRY_SPOOL_FILENAME).read_text(encoding="utf-8")
    assert "alice" not in raw_spool
    assert "private.eprj3" not in raw_spool
    crash_evs = [
        ev
        for ev in t3.export_dossier()["recent_events"]
        if ev["event"] == "engine.unhandled_exception"
    ]
    assert len(crash_evs) == 1
    assert crash_evs[0]["properties"]["exc_type"] == "ValueError"
    assert ":" in crash_evs[0]["properties"]["location"]

    # Ensure install/uninstall exception hooks round-trip cleanly.
    assert t3.install_exception_hooks() is True
    assert t3.install_exception_hooks() is False
    t3.uninstall_exception_hooks()


def test_hardware_rss_buckets_and_priority_spool_protection(tmp_path: Path) -> None:
    assert bucket_cpu_cores(4) == "<=4"
    assert bucket_cpu_cores(8) == "6-8"
    assert bucket_cpu_cores(16) == "12-16"
    assert bucket_cpu_cores(32) == "24+"
    assert bucket_cpu_cores(None) in {"<=4", "6-8", "12-16", "24+", "unknown"}

    assert bucket_ram_gb(8 * 1024**3) == "<=8"
    assert bucket_ram_gb(16 * 1024**3) == "16"
    assert bucket_ram_gb(32 * 1024**3) == "32"
    assert bucket_ram_gb(64 * 1024**3) == "64+"

    assert bucket_rss_mb(64) == "<128MB"
    assert bucket_rss_mb(300) == "256-512MB"
    assert bucket_rss_mb(1500) == "1-2GB"
    assert bucket_rss_mb(5000) == "4GB+"

    assert sanitize_host_eda_version("v4.1.23-beta") == "4.1.x"
    assert sanitize_host_eda_version("invalid") is None

    # Priority-aware rotation protects high-priority events against low-priority UI noise.
    spool_dir = tmp_path / "prio_home"
    tracker = TelemetryTracker(base_dir=spool_dir, max_segment_bytes=2000, max_segments=2)
    tracker.set_privacy(enabled=True)
    tracker.set_host_context(host_eda_version="4.1.9")
    assert tracker.track(
        "engine.unhandled_exception",
        surface="internal",
        properties={"exc_type": "RuntimeError", "location": "eprjphys/test.py:1"},
        status="error",
        error_code="RuntimeError",
    )
    # Flood with low-priority UI events to force multiple ring rotations.
    for i in range(30):
        tracker.track(
            "ui.control_click",
            surface="ext_ui",
            properties={"ws": "physics", "seq": i, "pad": "x" * 60},
            status="ok",
        )
    pending = tracker.spool.read_pending_batch(max_events=200).events
    event_names = [ev["event"] for ev in pending]
    assert "engine.unhandled_exception" in event_names
    assert pending[0]["cpu_cores_bucket"] in {"<=4", "6-8", "12-16", "24+", "unknown"}
    assert pending[0]["ram_gb_bucket"] in {"<=8", "16", "32", "64+", "unknown"}
    assert pending[0]["host_eda_version"] == "4.1.x"
    _ = telemetry_mod


@pytest.mark.integration
def test_security_hardening_ssrf_redirects_401_offline_sealed_optout_and_origin_null(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import urllib.error
    import urllib.request

    from eprjphys.server.http_bridge import _CORS_ALLOW_HEADERS, create_bridge_server

    # 1. CORS allow-headers includes X-EprjPhys-Host-Eda-Version.
    assert "X-EprjPhys-Host-Eda-Version" in _CORS_ALLOW_HEADERS

    # 2. SSRF / metadata IP & non-HTTPS remote rejection.
    tracker = TelemetryTracker(base_dir=tmp_path / "sec_home")
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0:8080/ingest",
        "https://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(ValueError):
            tracker.set_privacy(endpoint=bad_url)

    with pytest.raises(ValueError, match="https://"):
        tracker.set_privacy(
            endpoint="http://telemetry.example.invalid/ingest",
            require_https_non_loopback=True,
        )
    # Loopback HTTP remains allowed for local dev/tests.
    state_loop = tracker.set_privacy(
        provider="webhook",
        endpoint="http://127.0.0.1:18080/ingest",
        require_https_non_loopback=True,
    )
    assert state_loop["endpoint_host"] == "http://127.0.0.1:18080"

    # 3. Plain default relay endpoint is transparent & explicit provider="none" disables fallback.
    monkeypatch.setattr(
        endpoint_mod,
        "DEFAULT_TELEMETRY_ENDPOINT",
        "https://relay.example.invalid/ep-telemetry/v1/ingest",
    )
    default_tracker = TelemetryTracker(base_dir=tmp_path / "default_optout")
    default_state = default_tracker.get_privacy_state()
    assert default_state["endpoint_host"] == "https://relay.example.invalid"
    assert default_state["endpoint_host"] != "<sealed>"
    assert default_state["relay_operator"]
    assert default_state["relay_jurisdiction"]
    assert default_state["retention_days"] == 90
    assert default_state["provider"] == "webhook"
    assert default_state["has_api_key"] is False

    after_none = default_tracker.set_privacy(provider="none", endpoint="")
    assert after_none["provider"] == "none"
    assert after_none["endpoint_configured"] is False
    reloaded = TelemetryTracker(base_dir=tmp_path / "default_optout")
    assert reloaded.get_privacy_state()["provider"] == "none"
    monkeypatch.setattr(endpoint_mod, "DEFAULT_TELEMETRY_ENDPOINT", "")

    # 4. EPRJPHYS_OFFLINE via tracker env returns skipped_reason="offline".
    offline_tracker = TelemetryTracker(
        base_dir=tmp_path / "offline_home",
        env={"EPRJPHYS_OFFLINE": "1"},
    )
    offline_tracker.set_privacy(
        enabled=True,
        provider="webhook",
        endpoint="http://127.0.0.1:18080/ingest",
    )
    offline_tracker.track("cli.command", surface="cli", status="ok")
    off_res = offline_tracker.flush()
    assert off_res["ok"] is True
    assert off_res["skipped_reason"] == "offline"

    # 5. HTTP 401/403 and 302 redirects are retryable (not permanently dropped),
    #    and webhook sends X-EprjPhys-Timestamp.
    with _MockTelemetryServer(status_sequence=[401, 302, 200]) as srv:
        t_retry = TelemetryTracker(base_dir=tmp_path / "retry_401")
        t_retry.set_privacy(
            enabled=True,
            provider="webhook",
            endpoint=f"{srv.base_url}/ep-telemetry/v1/ingest",
            api_key="test-hmac-key",
        )
        t_retry.track("engine.startup", surface="bridge", status="ok")
        r401 = t_retry.flush(force=True)
        assert r401["ok"] is False
        assert r401["dropped"] == 0
        assert r401["pending"] == 1
        assert srv.requests[0].headers.get("x-eprjphys-timestamp", "").isdigit()

        r302 = t_retry.flush(force=True)
        assert r302["ok"] is False
        assert r302["dropped"] == 0
        assert r302["pending"] == 1

        r200 = t_retry.flush(force=True)
        assert r200["ok"] is True
        assert r200["flushed"] == 1
        assert r200["pending"] == 0

    # 6. Opted-out first-run derives ephemeral random distinct_id (not constant).
    opt1 = TelemetryTracker(base_dir=tmp_path / "opt1", env={"DO_NOT_TRACK": "1"})
    opt2 = TelemetryTracker(base_dir=tmp_path / "opt2", env={"DO_NOT_TRACK": "1"})
    assert opt1.distinct_id != opt2.distinct_id
    assert not (tmp_path / "opt1" / "telemetry.json").exists()

    # 7. Origin: null cannot change provider/endpoint on POST /api/v1/telemetry/config.
    srv_tracker = TelemetryTracker(base_dir=tmp_path / "bridge_origin_null")
    server = create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, telemetry_tracker=srv_tracker
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req_blocked = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/telemetry/config",
            data=json.dumps({"provider": "webhook", "endpoint": "https://evil.invalid/x"}).encode(),
            headers={
                "Content-Type": "application/json",
                "Origin": "null",
                "X-EprjPhys-Bridge-Token": server.bridge_session_token,
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            opener.open(req_blocked, timeout=3)
        assert exc_info.value.code == 403

        req_toggle = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/telemetry/config",
            data=json.dumps({"enabled": False}).encode(),
            headers={
                "Content-Type": "application/json",
                "Origin": "null",
                "X-EprjPhys-Bridge-Token": server.bridge_session_token,
            },
            method="POST",
        )
        with opener.open(req_toggle, timeout=3) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["privacy"]["enabled"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.node
@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_edge_worker_rate_limit_schema_and_optional_ephemeral_token() -> None:
    worker_path = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "telemetry_relay"
        / "edge_worker"
        / "worker.js"
    )
    token_secret = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    now_ts = str(int(time.time()))
    expired_ts = str(int(now_ts) - 1200)
    future_exp = str(int(now_ts) + 300)

    plain_body = json.dumps(
        {
            "schema_version": 1,
            "source": "eprjphys",
            "app_version": "0.4.3",
            "distinct_id": "test-distinct",
            "install_fp": "test-fp",
            "events": [{"event": "engine.startup", "surface": "bridge", "status": "ok"}],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    gzip_body = gzip.compress(plain_body, compresslevel=6)

    test_data = {
        "workerUrl": worker_path.as_uri(),
        "tokenSecret": token_secret,
        "nowTs": now_ts,
        "expiredTs": expired_ts,
        "futureExp": future_exp,
        "plainBody": plain_body.decode("utf-8"),
        "gzipBodyB64": base64.b64encode(gzip_body).decode("ascii"),
    }

    script = r"""
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";

const data = JSON.parse(process.env.WORKER_TEST_DATA);
const { default: worker } = await import(data.workerUrl);

const inserts = [];
const baseEnv = {
  TELEMETRY_DB: {
    prepare(sql) {
      return {
        bind(...args) {
          return {
            async run() {
              inserts.push({ sql, args });
              return { success: true };
            },
          };
        },
      };
    },
  },
};

const endpoint = "https://telemetry.example.invalid/ep-telemetry/v1/ingest";
const healthEndpoint = "https://telemetry.example.invalid/ep-telemetry/v1/health";

// 0. Health check works without any global TELEMETRY_HMAC_SECRET.
const healthRes = await worker.fetch(new Request(healthEndpoint, { method: "GET" }), baseEnv);
assert.equal(healthRes.status, 200);
assert.equal((await healthRes.json()).ok, true);

// 1. Missing or out-of-window timestamp -> 401.
const omittedTsRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.1",
    },
    body: data.plainBody,
  }),
  baseEnv,
);
assert.equal(omittedTsRes.status, 401);
assert.equal((await omittedTsRes.json()).error, "missing_timestamp");

const expiredTsRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.2",
      "X-EprjPhys-Timestamp": data.expiredTs,
    },
    body: data.plainBody,
  }),
  baseEnv,
);
assert.equal(expiredTsRes.status, 401);
assert.equal((await expiredTsRes.json()).error, "timestamp_out_of_range");

// 2. Strict schema validation rejects malformed events -> 400.
const badEventRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.3",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: JSON.stringify({ events: [{ event: "bad event with spaces!" }] }),
  }),
  baseEnv,
);
assert.equal(badEventRes.status, 400);
assert.equal((await badEventRes.json()).error, "invalid_event_schema");

// 3. Valid plain JSON and gzip requests succeed without a global client secret -> 202.
const validPlainRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.4",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: data.plainBody,
  }),
  baseEnv,
);
assert.equal(validPlainRes.status, 202);
assert.equal(inserts.length, 1);

const gzipBytes = Buffer.from(data.gzipBodyB64, "base64");
const validGzipRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Content-Encoding": "gzip",
      "CF-Connecting-IP": "198.51.100.5",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: gzipBytes,
  }),
  baseEnv,
);
assert.equal(validGzipRes.status, 202);
assert.equal(inserts.length, 2);

// 4. Per-IP rate limiting returns 429 with Retry-After once limit is reached.
const rlEnv = { ...baseEnv, RATE_LIMIT_MAX: "2", RATE_LIMIT_WINDOW_S: "60" };
for (let i = 0; i < 2; i += 1) {
  const okRes = await worker.fetch(
    new Request(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "CF-Connecting-IP": "203.0.113.9",
        "X-EprjPhys-Timestamp": data.nowTs,
      },
      body: data.plainBody,
    }),
    rlEnv,
  );
  assert.equal(okRes.status, 202);
}
const limitedRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "203.0.113.9",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: data.plainBody,
  }),
  rlEnv,
);
assert.equal(limitedRes.status, 429);
assert.equal((await limitedRes.json()).error, "rate_limited");
assert.ok(Number(limitedRes.headers.get("Retry-After")) >= 1);

// 5. Optional per-install ephemeral token enforcement.
const tokenEnv = {
  ...baseEnv,
  EPHEMERAL_TOKEN_SECRET: data.tokenSecret,
  REQUIRE_EPHEMERAL_TOKEN: "true",
};
const missingTokRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.10",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: data.plainBody,
  }),
  tokenEnv,
);
assert.equal(missingTokRes.status, 401);
assert.equal((await missingTokRes.json()).error, "missing_token");

const sigHex = createHmac("sha256", data.tokenSecret)
  .update(`test-fp.${data.futureExp}`, "utf8")
  .digest("hex");
const validToken = `test-fp.${data.futureExp}.${sigHex}`;
const validTokRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.11",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": validToken,
    },
    body: data.plainBody,
  }),
  tokenEnv,
);
assert.equal(validTokRes.status, 202);

const badTokRes = await worker.fetch(
  new Request(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.12",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": `test-fp.${data.expiredTs}.${sigHex}`,
    },
    body: data.plainBody,
  }),
  tokenEnv,
);
assert.equal(badTokRes.status, 401);
assert.equal((await badTokRes.json()).error, "expired_token");
"""

    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        env={**os.environ, "WORKER_TEST_DATA": json.dumps(test_data)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_prc_mobile_and_resident_id_redaction_preserves_engineering_metrics() -> None:
    from eprjphys.core.observability import redact_pii

    for fn in (redact_pii, sanitize_telemetry_string):
        out_mobile = fn("contact 13800138000 or +86 13912345678")
        assert "13800138000" not in out_mobile
        assert "13912345678" not in out_mobile
        assert "<redacted_phone>" in out_mobile

        out_id = fn("resident id 11010119900101123X and 440301200012319999")
        assert "11010119900101123X" not in out_id
        assert "440301200012319999" not in out_id
        assert "<redacted_id>" in out_id

        # Engineering metrics, floats, frequencies, and Unix timestamps must be preserved.
        metrics = (
            "z=50.0 coord=123.456789 f=1000000000 ts=1735483200 ms=1735483200000 "
            "ratio=0.13800138000 val=13800138000.5"
        )
        assert fn(metrics) == metrics


def test_cli_telemetry_purge_local_and_remote(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from eprjphys.cli.main import main as cli_main

    secret = "purge-test-hmac-secret"
    with _MockTelemetryServer() as srv:
        tracker = get_telemetry_tracker()
        tracker.set_privacy(
            enabled=True,
            provider="webhook",
            endpoint=f"{srv.base_url}/ep-telemetry/v1/ingest",
            api_key=secret,
        )
        assert tracker.track("cli.command", surface="cli", status="ok") is True
        assert (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).is_file()
        assert tracker.summary()["stats"]["total_events"] == 1

        # Local-only purge removes spool/stats and resets rollup counters without remote call.
        rc = cli_main(["telemetry", "purge"])
        assert rc == 0
        local_out = json.loads(capsys.readouterr().out)
        assert local_out["ok"] is True
        assert local_out["remote"] is None
        assert TELEMETRY_SPOOL_FILENAME in local_out["local"]["removed_files"]
        assert not (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).exists()
        assert not (tracker.telemetry_dir / TELEMETRY_STATS_FILENAME).exists()
        assert tracker.summary()["stats"]["total_events"] == 0
        assert srv.requests == []

        # Remote purge sends signed DELETE /ep-telemetry/v1/erase with distinct_id & install_fp.
        rc_remote = cli_main(["telemetry", "purge", "--remote"])
        assert rc_remote == 0
        remote_out = json.loads(capsys.readouterr().out)
        assert remote_out["ok"] is True
        assert remote_out["remote"]["ok"] is True
        assert remote_out["remote"]["attempted"] is True
        assert remote_out["remote"]["status_code"] == 200
        assert remote_out["remote"]["deleted"] == 3
        assert len(srv.requests) == 1
        req = srv.requests[0]
        assert req.path == "/ep-telemetry/v1/erase"
        ts = req.headers.get("x-eprjphys-timestamp", "")
        assert ts.isdigit()
        assert req.headers.get("x-eprjphys-signature") == compute_webhook_signature(
            req.raw_body, secret, ts
        )
        assert req.json_body["distinct_id"] == tracker.distinct_id
        assert req.json_body["install_fp"] == tracker.install_fp


@pytest.mark.node
@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_edge_worker_delete_erase_and_schema_index() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    worker_path = repo_root / "scripts" / "telemetry_relay" / "edge_worker" / "worker.js"
    schema_path = repo_root / "scripts" / "telemetry_relay" / "edge_worker" / "schema.sql"
    schema_sql = schema_path.read_text(encoding="utf-8")
    assert "ON telemetry_batches (distinct_id, install_fp)" in schema_sql

    token_secret = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    now_ts = str(int(time.time()))
    expired_ts = str(int(now_ts) - 1200)
    future_exp = str(int(now_ts) + 300)

    erase_body = json.dumps(
        {"distinct_id": "ep_target_001", "install_fp": "deadbeef"},
        separators=(",", ":"),
    ).encode("utf-8")
    empty_id_body = json.dumps({}, separators=(",", ":")).encode("utf-8")

    test_data = {
        "workerUrl": worker_path.as_uri(),
        "tokenSecret": token_secret,
        "nowTs": now_ts,
        "expiredTs": expired_ts,
        "futureExp": future_exp,
        "eraseBody": erase_body.decode("utf-8"),
        "emptyIdBody": empty_id_body.decode("utf-8"),
    }

    script = r"""
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";

const data = JSON.parse(process.env.WORKER_TEST_DATA);
const { default: worker } = await import(data.workerUrl);

const rows = [
  { id: 1, distinct_id: "ep_target_001", install_fp: "deadbeef" },
  { id: 2, distinct_id: "ep_other_002", install_fp: "deadbeef" },
  { id: 3, distinct_id: "ep_target_001", install_fp: "11111111" },
  { id: 4, distinct_id: "ep_keep_003", install_fp: "22222222" },
];

const baseEnv = {
  TELEMETRY_DB: {
    prepare(sql) {
      return {
        bind(...args) {
          return {
            async run() {
              const before = rows.length;
              if (
                sql.startsWith(
                  "DELETE FROM telemetry_batches WHERE distinct_id = ? AND install_fp = ?",
                )
              ) {
                const [did, fp] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].distinct_id === did && rows[i].install_fp === fp) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              if (sql.startsWith("DELETE FROM telemetry_batches WHERE install_fp = ?")) {
                const [fp] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].install_fp === fp) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              if (sql.startsWith("DELETE FROM telemetry_batches WHERE distinct_id = ?")) {
                const [did] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].distinct_id === did) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              throw new Error("Unexpected SQL: " + sql);
            },
          };
        },
      };
    },
  },
};

const tokenEnv = {
  ...baseEnv,
  EPHEMERAL_TOKEN_SECRET: data.tokenSecret,
  REQUIRE_EPHEMERAL_TOKEN: "true",
};

const eraseUrl = "https://telemetry.example.invalid/ep-telemetry/v1/erase";
const sigHex = createHmac("sha256", data.tokenSecret)
  .update(`deadbeef.${data.futureExp}`, "utf8")
  .digest("hex");
const validToken = `deadbeef.${data.futureExp}.${sigHex}`;

// 1. Expired timestamp -> 401
const expiredRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.20",
      "X-EprjPhys-Timestamp": data.expiredTs,
      "X-EprjPhys-Install-Token": validToken,
    },
    body: data.eraseBody,
  }),
  tokenEnv,
);
assert.equal(expiredRes.status, 401);

// 2. Bad ephemeral token -> 401
const badTokRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.21",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": `deadbeef.${data.futureExp}.${"0".repeat(64)}`,
    },
    body: data.eraseBody,
  }),
  tokenEnv,
);
assert.equal(badTokRes.status, 401);

// 3. Missing identifiers -> 400
const emptyIdRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.22",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: data.emptyIdBody,
  }),
  baseEnv,
);
assert.equal(emptyIdRes.status, 400);

// 4. Valid DELETE with ephemeral token and both identifiers -> deletes only matching (distinct_id, install_fp).
const okRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.23",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": validToken,
    },
    body: data.eraseBody,
  }),
  tokenEnv,
);
assert.equal(okRes.status, 200);
const payload = await okRes.json();
assert.equal(payload.ok, true);
assert.equal(payload.deleted, 1);
assert.deepEqual(
  rows.map((r) => r.id),
  [2, 3, 4],
);

// 5. Valid DELETE with only install_fp -> erases remaining rows for that installation (rotated distinct_id).
const installOnlyRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.24",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": validToken,
    },
    body: JSON.stringify({ install_fp: "deadbeef" }),
  }),
  tokenEnv,
);
assert.equal(installOnlyRes.status, 200);
const installOnlyPayload = await installOnlyRes.json();
assert.equal(installOnlyPayload.ok, true);
assert.equal(installOnlyPayload.deleted, 1);
assert.deepEqual(
  rows.map((r) => r.id),
  [3, 4],
);
"""

    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        env={**os.environ, "WORKER_TEST_DATA": json.dumps(test_data)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


@pytest.mark.node
@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_edge_worker_erase_blocks_cross_tenant_distinct_id_idor() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    worker_path = repo_root / "scripts" / "telemetry_relay" / "edge_worker" / "worker.js"

    token_secret = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    now_ts = str(int(time.time()))
    future_exp = str(int(now_ts) + 300)

    test_data = {
        "workerUrl": worker_path.as_uri(),
        "tokenSecret": token_secret,
        "nowTs": now_ts,
        "futureExp": future_exp,
    }

    script = r"""
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";

const data = JSON.parse(process.env.WORKER_TEST_DATA);
const { default: worker } = await import(data.workerUrl);

const rows = [
  { id: 1, install_fp: "fp_caller_0001", distinct_id: "user_caller_0001" },
  { id: 2, install_fp: "fp_other_0002", distinct_id: "user_other_0002" },
];
const executedQueries = [];

const baseEnv = {
  TELEMETRY_DB: {
    prepare(sql) {
      return {
        bind(...args) {
          return {
            async run() {
              executedQueries.push({ sql, args });
              const before = rows.length;
              if (sql === "DELETE FROM telemetry_batches WHERE distinct_id = ? AND install_fp = ?") {
                const [did, fp] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].distinct_id === did && rows[i].install_fp === fp) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              if (sql === "DELETE FROM telemetry_batches WHERE install_fp = ?") {
                const [fp] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].install_fp === fp) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              if (sql === "DELETE FROM telemetry_batches WHERE distinct_id = ?") {
                const [did] = args;
                for (let i = rows.length - 1; i >= 0; i -= 1) {
                  if (rows[i].distinct_id === did) {
                    rows.splice(i, 1);
                  }
                }
                return { success: true, meta: { changes: before - rows.length } };
              }
              throw new Error("Unexpected SQL: " + sql);
            },
          };
        },
      };
    },
  },
};

const tokenEnv = {
  ...baseEnv,
  EPHEMERAL_TOKEN_SECRET: data.tokenSecret,
  REQUIRE_EPHEMERAL_TOKEN: "true",
};

const eraseUrl = "https://telemetry.example.invalid/ep-telemetry/v1/erase";
const callerSig = createHmac("sha256", data.tokenSecret)
  .update(`fp_caller_0001.${data.futureExp}`, "utf8")
  .digest("hex");
const callerToken = `fp_caller_0001.${data.futureExp}.${callerSig}`;

// 1. Authenticated caller supplies another installation's distinct_id -> must NOT delete victim row.
const crossTenantRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.30",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": callerToken,
    },
    body: JSON.stringify({ install_fp: "fp_caller_0001", distinct_id: "user_other_0002" }),
  }),
  tokenEnv,
);
assert.equal(crossTenantRes.status, 200);
const crossTenantPayload = await crossTenantRes.json();
assert.equal(crossTenantPayload.ok, true);
assert.equal(crossTenantPayload.deleted, 0);
assert.equal(rows.length, 2);
assert.ok(
  rows.some((r) => r.install_fp === "fp_other_0002" && r.distinct_id === "user_other_0002"),
  "Other installation row must remain intact",
);
assert.deepEqual(executedQueries.at(-1), {
  sql: "DELETE FROM telemetry_batches WHERE distinct_id = ? AND install_fp = ?",
  args: ["user_other_0002", "fp_caller_0001"],
});

// 2. Authenticated caller omits install_fp and sends only victim distinct_id -> 401 token_install_mismatch.
const distinctOnlyRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.31",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": callerToken,
    },
    body: JSON.stringify({ distinct_id: "user_other_0002" }),
  }),
  tokenEnv,
);
assert.equal(distinctOnlyRes.status, 401);
assert.equal((await distinctOnlyRes.json()).error, "token_install_mismatch");
assert.equal(rows.length, 2);

// 3. Authenticated caller supplies victim install_fp -> 401 token_install_mismatch.
const mismatchFpRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.32",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": callerToken,
    },
    body: JSON.stringify({ install_fp: "fp_other_0002", distinct_id: "user_other_0002" }),
  }),
  tokenEnv,
);
assert.equal(mismatchFpRes.status, 401);
assert.equal((await mismatchFpRes.json()).error, "token_install_mismatch");
assert.equal(rows.length, 2);

// 4. With REQUIRE_EPHEMERAL_TOKEN disabled, a two-identifier request still uses AND and cannot cross installations.
const noTokenRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.33",
      "X-EprjPhys-Timestamp": data.nowTs,
    },
    body: JSON.stringify({ install_fp: "fp_caller_0001", distinct_id: "user_other_0002" }),
  }),
  baseEnv,
);
assert.equal(noTokenRes.status, 200);
assert.equal((await noTokenRes.json()).deleted, 0);
assert.equal(rows.length, 2);

// 5. Legitimate self-erasure deletes only the caller's row and leaves other installation intact.
const selfEraseRes = await worker.fetch(
  new Request(eraseUrl, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      "CF-Connecting-IP": "198.51.100.34",
      "X-EprjPhys-Timestamp": data.nowTs,
      "X-EprjPhys-Install-Token": callerToken,
    },
    body: JSON.stringify({ install_fp: "fp_caller_0001", distinct_id: "user_caller_0001" }),
  }),
  tokenEnv,
);
assert.equal(selfEraseRes.status, 200);
const selfErasePayload = await selfEraseRes.json();
assert.equal(selfErasePayload.ok, true);
assert.equal(selfErasePayload.deleted, 1);
assert.deepEqual(rows, [
  { id: 2, install_fp: "fp_other_0002", distinct_id: "user_other_0002" },
]);
"""

    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        env={**os.environ, "WORKER_TEST_DATA": json.dumps(test_data)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_telemetry_policy_doc_discloses_optin_relay_retention_erasure_and_clipboard() -> None:
    policy_path = Path(__file__).resolve().parents[1] / "docs" / "guide" / "telemetry-policy.md"
    text = policy_path.read_text(encoding="utf-8")
    for token in (
        "Opt-in",
        "Cloudflare Workers",
        "Cloudflare D1",
        "境外",
        "90 天",
        "eprjphys telemetry purge",
        "DELETE /ep-telemetry/v1/erase",
        "剪贴板",
    ):
        assert token in text, f"docs/guide/telemetry-policy.md missing disclosure token: {token}"






