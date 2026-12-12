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

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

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
    bucket_duration_ms,
    compute_webhook_signature,
    derive_telemetry_identity,
    get_install_fingerprint,
    get_telemetry_tracker,
    reset_default_tracker,
    resolve_telemetry_dir,
    sanitize_event_name,
    sanitize_properties,
    sanitize_telemetry_string,
    sanitize_tool_args,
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
            def do_POST(self) -> None:  # noqa: N802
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
                body = b'{"ok":true}' if 200 <= status < 300 else b'{"ok":false}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        host, port = self._server.server_address
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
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
    assert cfg1.enabled is True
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
    assert dossier["kind"] == "eprjphys_telemetry_dossier"
    assert len(dossier["recent_events"]) == 1


# ---------------------------------------------------------------------------
# 4. Spool rotation, cursor persistence, thread safety, ingest_batch & stats
# ---------------------------------------------------------------------------
def test_spool_ring_rotation_and_cursor_persistence(tmp_path: Path) -> None:
    spool_dir = tmp_path / "rot_home"
    # Small 2400-byte segment (~5 events/segment) to force multiple rotations deterministically.
    tracker = TelemetryTracker(base_dir=spool_dir, max_segment_bytes=2400, max_segments=2)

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
    tracker.set_privacy(provider="posthog", endpoint="http://127.0.0.1:1", api_key="k")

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

    t0 = time.perf_counter()
    threads = [threading.Thread(target=_worker, args=(tid,)) for tid in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5.0)
    elapsed_s = time.perf_counter() - t0

    assert errors == []
    assert elapsed_s < 5.0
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
        expected_sig = compute_webhook_signature(req.raw_body, secret)
        assert req.headers.get("x-eprjphys-signature") == expected_sig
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
        tracker.set_privacy(provider="posthog", endpoint=srv.base_url, api_key="k")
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
        tracker2.set_privacy(provider="posthog", endpoint=srv_400.base_url, api_key="k")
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
        tracker.set_privacy(provider="posthog", endpoint=srv.base_url, api_key="k")
        tracker.track("cli.rate_limited", surface="cli")

        res = tracker.flush(timeout_s=2.0)
        assert res["ok"] is False
        assert res["pending"] == 1
        assert res["backoff_s"] == pytest.approx(12.0, abs=0.01)


def test_background_worker_flushes_and_stops_cleanly() -> None:
    with _MockTelemetryServer() as srv:
        tracker = TelemetryTracker()
        tracker.set_privacy(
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

